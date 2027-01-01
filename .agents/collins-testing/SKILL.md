---
name: collins-testing
description: >-
  How Collins is tested and how to test a change in it: the GTK-free pytest
  unit suite and its import blocklist, the scripts/check_*.py end-to-end
  checks driven by scripts/run_e2e.py under a headless display, the claude
  shim pattern, headless probe scripts, ruff, and what CI runs. Use whenever writing or running tests for Collins, adding
  an e2e check, debugging a CI-only failure (e2e flaky, idle starvation, a
  dialog on top), or deciding where a piece of logic must live so it can be
  tested.
---

# Testing Collins

## The two suites

**Unit suite** — `python3 -m pytest tests/ -q`. Runs on `python3-gi` alone:
GLib, GObject and Gio are importable, but `tests/conftest.py` installs a
meta-path finder that raises `ImportError` for `gi.repository.{Gtk, Adw, Gdk,
Gsk, Graphene, Vte}`, in both import styles (`gi.require_version` and a bare
`from gi.repository import Gtk`). So a test may import only GTK-free modules.
This is why the codebase splits every feature into a pure module (`editorfiles`,
`gitinfo`, `docktree`, `prstatus`, `notifycenter`, `traymodel`, `composerkeys`,
`gitloads`, `diffmodel`, `gitpatch`, `gitfresh`, …) and a widget module that imports it. If logic you want to test
sits in a widget module, move it into the pure sibling first — that is the
convention, not a workaround. Modules whose pure half needs key constants
spell keyvals and modifier bits as integers for the same reason
(`composerkeys`, `panelkeys`).

**The pathless test** (`tests/test_client_is_pathless.py`, required: it
runs with the rest of the suite and needs only `ast`). `tests/pathless.py`
walks every GTK module and the `CLIENT_HELPERS` for filesystem and
subprocess calls; each site (``module:qualname:call``) must be in
`tests/pathless_allowlist.py`, and each entry must still match a site.
The list is final since PR-2.8: a new `os.path.isdir`,
`Path.read_text`, `shutil.which` or `subprocess` call in a widget module
fails the suite until it is filed, and each group is pinned by its size
(`DEVICE` per module too), so filing one is an edit of the test that a
reviewer sees; only this device's own files and gated local extras
belong. Ask the service instead (`remotefiles.stat_path` and
friends, off the main loop). The four groups have a rule each: `DEVICE`
is this device's own files and programs (and the one site that runs a
command for a session the person allowed it to, `reachclient`, with the
one that starts the guard beside it: another is a decision about client
reach, not a line to add); a `LOCAL_EXTRAS` site must be
**behind** `apilink.is_local()` in its own function
(`pathless.function_asks_local` reads the AST: every call of the site
after an earlier `if not apilink.is_local(): return` in the function's
own body, or inside `if apilink.is_local():`, or after the ask in the
same `and`. The ask is `apilink`'s function, called: not the bare
attribute, not another object's `is_local()`, not one after the read, in
another branch, inside a lambda or bound to a name first; a closure does
not inherit its parent's ask). Every function a qualname names is held
to the ask (a property's getter and its setter), and a function that
binds `apilink` itself has none. Since PR-3.0 (D59) the list is those
two groups and `NOT_A_SITE` only: `UNRULED` (three sites) and
`RECORDED` (four `gitloads` default arguments) were ruled and moved, and
importing either from `pathless_allowlist` fails a test.

**When the test names a site that is no read.** The any-receiver words
and the name hints match by name: `entry.is_dir()` on a service fact,
`decoder.load_bytes(data)`, a `Gtk.Root` called `root` with
`.resolve()`. Such a site has no truthful group. Rename a local variable
that only looks like a path; otherwise add the site to
`pathless_allowlist.NOT_A_SITE` with the number of calls it covers and
a line saying what the receiver is, and edit
`test_what_is_no_site_is_pinned_with_its_reason_and_its_count` in the
same diff. The failing test prints the four answers (ask the service;
gate and `LOCAL_EXTRAS`; `DEVICE`; `NOT_A_SITE`). `HONEST` in the test
is the table of what the walker says of honest code.

**What the walker reads, and what it does not.** It resolves import
aliases (`import shutil as sh`, `from os import path as P`), follows a
name bound to a path or a `Gio.File` inside a function (an assignment, a
tuple, a walrus, a `Path` annotation or default, a loop over
`.iterdir()`, a name bound to a bound name), looks through a path's own
method chains (`Path(p).expanduser().resolve().is_dir()`), takes
`is_dir` / `is_file` / `read_text` / `iterdir` and the other names only
a path has on any receiver at all, and counts a site's function that is
handed on or bound without being called (`map(os.path.isdir, ps)`, a
`run=subprocess.run` default; a path's method the same: `filter(Path.
is_dir, ps)`, `key=Path.stat`), and takes the names only a `Gio.File`
has (`load_contents`, `load_bytes`, `query_info`, `query_exists`, …)
and `spawn_async` / `spawn_with_fds_async` / `spawnv` on any receiver,
the keyword-property constructors of the GTK file openers
(`Gtk.Picture(file=g)`, `GtkSource.FileLoader(buffer=b, location=f)`)
and `set_property("file", …)`, `io.FileIO` / `io.open_code` /
`posixpath.*`, and a `Gio.File` renamed, re-moded or made
(`set_display_name`, `set_attribute*`, `new_tmp`): the five families the
2026-10-18 Fable pass found missing. And, since PR-3.0, the launchers:
`Gtk.FileLauncher.new`, `Gtk.UriLauncher.new`,
`Gio.AppInfo.launch_default_for_uri(_async)`, `open_containing_folder`
and `launch_uris*` on any receiver, and `launch` on a receiver named for
an app's info (`info`, `app_info`): a launch of a web address or of a
file this device has is `DEVICE`, anything else a local extra behind the
ask. `test_the_walker_catches` and
`test_the_walker_is_known_to_miss` are tables of both: add a row when
the vocabulary changes. It does **not** follow calls: a site is named by
the function the read is written in, so a widget calling a disk-reading
function of `sessions`, `providers`, `clonerepo`, `panelhistory` or a
helper of its own module is invisible to it. Nor does it see a hintless
receiver for the method names other objects share (`p.exists()`,
`self._thing.unlink()`, `write_text`), `launch` on an app's info whose
name does not say so, `expanduser` / `abspath`, a star
import, `asyncio` / `pty` / `multiprocessing`, or a read through
another library. Check those by hand when adding one. The
ones known today are recorded (spec D50; D54 ruled and PR-3.0 moved the
first list's): the record is the comment in
`tests/pathless_allowlist.py`, which names every form the walker misses.

**The families walker** (`tests/test_client_families.py`, required). The
window hides a family the service does not list and never sends its requests
(server-side spec D5). The test walks every client module with `ast` for a
dict literal whose `"t"` is a type of a family other than `core`, the two
`core` forms a family owns (`spawn` with `kind: "shell"`, `close` with `mode:
"background"`) and every `http_get` / `http_put`, and holds each to
`apilink.has` of that family, earlier in the same function and in a shape
`pathless.behind_an_ask` reads (the pathless walker's own: `if not
apilink.has(...): return`, inside `if apilink.has(...):`, after it in an `and`).
A new family request fails the suite until it asks; `ASKED_ELSEWHERE` is the
list of those that cannot, each with its reason. It reads no surface: a
button left showing is `check_server_families.py`'s to find. The file's second
half calls each transport with the family gone and asserts nothing reached the
link. `apilink.has` answers yes with no link and for a fake with no hello
(`families` None), so a unit test of a mirror is unchanged; a test of the gate
installs a link with `families` set (`no_families` in
`tests/test_clientsession.py`). The same file holds what is read as a widget is
built (ruling 20): no `apilink.has` directly in a constructor's body, unless that
widget is rebuilt on a hello or built as it opens (`BUILT_AGAIN`, each with its
reason), and every `_sync_*` that asks is reached from its class's
`apply_families`.

Fixtures worth knowing (all in `tests/conftest.py`): `projects_dir` (a fake
`~/.claude/projects` with two projects, monkeypatched into `sessions` and
forcing `ClaudeProvider.available()` True), `app_state` (an `AppState`
isolated to a temp config dir, panel-history dir redirected), and an autouse
fixture clearing `prstatus._listeners` (every `SessionStore` a test builds
registers a `PrStore` there). `make_transcript_lines(cwd, text)` builds
realistic JSONL entries. **No test runs a command of the real CLI**: `conftest`
refuses any `providers.run_cli` whose program is not one staged under pytest's
own directories, a `claude stop` above all. Nor is a real one started by any other
road: `conftest._start_no_real_cli` is an audit hook, there from the import to
the end of the process, that refuses a `claude` or a `gh` no test staged to `Popen`,
`posix_spawn` and every `exec`, a forked pty child's included. It is no fixture
because a `SessionStore` over sessions with no name asks for their titles on a
thread that outlives its test: with the test's PATH put back, that thread found
the dev box's own and ran it on the user's login. So a test that starts a store
sets `title_model` to `"none"`. The hook sees nothing that a **shell** starts: a
test that types a command has a staged CLI first on the shell's PATH, and a
service of its own a scratch `HOME` (`LiveService` gives one), since a login
shell reads the profile there and Ubuntu's puts `~/.local/bin` first. To look for
a leak, run the suite under `env -i` with a `claude` that logs its argv first on
PATH and in the `.profile` and `.bashrc` of a scratch `HOME`: it must log
nothing. Modules with injectable transports (`usage`,
`remotearchive`, `remoteimages`, `updatecheck`, `claudemodels`) are tested
against fakes or a local HTTP server, never the network.

**The weak-handlers test** (`tests/test_weak_handlers.py`, required; the walker
is `tests/weak_handlers.py`). In a module of its `CONVERTED` no handler, func
setter, transform or callback handed to a converted class names `self` unless it
goes through `weakly`, and nothing makes a Python weak reference. A failing site
is answered by converting it, or, for an owner that lives as long as the window
or for a false positive, by a line in `STRONG_OK` with its reason and the pinned
`STRONG_OK_CALLS`. Converting a module is adding its name. The walker reads
spellings: `CATCHES`, `MISSES` and `HONEST` are the tables of what it sees, and
what it misses (a name bound to a bound method, a lambda's `run=handler`, a user
argument that reaches the widget, a helper that captures its own widget) is the
leak check's to find. A `weakly.connect` without the `dead=` its signal needs is
nobody's to find but the reader's. Two more rules hold in those modules: **no
handler of any kind on the literal `"destroy"`**, with no list of exceptions, and
**no `.set_parent(`** outside `SET_PARENT_OK`, which is for a custom container's
own children and never for a popover (`contextmenu` parents those).

**E2E checks** — `scripts/check_<name>.py`, each a self-contained script that
stages its own scratch tree and app id, builds a real `App`, drives real
widgets (and where needed a real VTE child behind a `claude` shim on `PATH`),
prints `ok`/`FAIL` lines and exits non-zero on failure. `scripts/run_e2e.py`
discovers them (no registration), runs them serially — each under its own
`dbus-run-session` so bus-name owners like `check_status_icon.py` never
collide — with a per-check timeout, one retry (a pass on retry is reported
"flaky", not failed), and a GitHub step summary. Run locally behind the
headless compositor so nothing appears on screen:

```bash
bash .agents/capture-screenshots/scripts/with-headless-display.sh \
    python3 scripts/run_e2e.py --only new_chat --timeout 120
bash .agents/capture-screenshots/scripts/with-headless-display.sh \
    python3 scripts/run_e2e.py --shard 2/5          # what CI's second leg runs
python3 scripts/run_e2e.py --list --shard 2/5       # …and its estimate; no display needed
```

One check at a time, on one machine. Each brings a compositor, portals, a
service and a window, and a user has 128 inotify instances for all of them
(`fs.inotify.max_user_instances`): seven side by side reached it, and five
failed on watches that were refused ("a watch of … was refused"), which looks
like load and is not. For load, run the check alone with a busy loop per core.

**No check asks the desktop's portals.** A GTK start asks `org.freedesktop.
portal.Desktop` three things (Settings, the host Registry, and Inhibit with the
first window) and libadwaita one to four more, each blocking for D-Bus' 25 s
when nothing answers: measured on a bus whose portal never does, 75 s of GTK
and 25 to 100 s of libadwaita before the first frame, 0.2 s without. A dev box
whose `xdg-desktop-portal` is stuck is such a bus, and a check run straight
under the wrapper is on it (the runner gives each a bus of its own), so checks
with a 100 s deadline "timed out" there. The wrapper and `run_e2e.py` (CI has no
wrapper) both export `ADW_DISABLE_PORTAL=1` and `GDK_DEBUG=no-portals`. Both are
needed with GTK 4.22 and libadwaita 1.9, each library having its own;
`GTK_USE_PORTAL` was GTK 3's, and GTK 4 does not read it. No check is about a
portal: those that reach a `Gtk.UriLauncher`, a `FileLauncher` or a `FileDialog`
put a recorder in its place. One that is to be sets both variables back in its
preamble, before Gtk is imported.

The uploads are isolated twice over. The wrapper exports one scratch
`COLLINS_UPLOADS_DIR` for everything it runs (so a check run directly
under it never touches `~/.local/share/collins/uploads`), and the runner
gives each run of a check a fresh directory inside whatever the
environment names, a retry included. Both matter: `check_composer_paste.py`
and `check_drop_upload.py` count the files in the pending folder, and
with only the wrapper's directory they shared it, so under one wrapper
`drop_upload` found `composer_paste`'s two pastes and failed on the count
(CI never saw it: `xvfb-run` sets no `COLLINS_UPLOADS_DIR`, so the runner
minted one per check there). A check that counts its uploads also sets
`COLLINS_UPLOADS_DIR` in its own preamble, as those two do, so a direct
run is isolated as well.

The service and the mirrors have modules of their own. `tests/test_remote_state.py`
drives `remotestate.RemoteState` through a fake link that holds every reply
until the test answers it (a refused write reverts, notifies and toasts; an
event landing while a write is unanswered does not clobber it; the draft
debounce, with a fake timer; `get_setting`'s routing). `tests/test_remote_store.py`
runs the real `ServiceCore` (its own `AppState` and a `SessionStore` fed the
`projects_dir` sessions) behind `tests/inproc.py`, the unit suite's in-process
harness (`LoopbackServer` / `LoopbackLink` over a core: the same dicts and
bytes a socket carries, validated both ways, no socket and no thread; test
code only, nothing in `collins/` imports it) with both mirrors on it: the
snapshot, an `item` moving one property and its signal, every mutation,
archived paging, the service refusing a device setting. Where the socket
itself is the subject (`test_api_client.py`, `test_service_main.py`),
`tests/liveservice.py` starts a real `collins-service` subprocess on scratch
directories (with `COLLINS_KEEPER=none` unless built with `keeper=True`:
a keeper outlives the service by design, so a live service with one needs
`LiveService.close()`, which stops the keeper too by the pid file beside
its socket; `tests/test_keeper.py` is the spike's cases as tests, the pty
server adopting through a keeper, and a real service restarted under a
running shell). A machine that goes down is both killed and another
`COLLINS_BOOT_ID` in `live.env` for the next `start`; `live.log` is a file for
the service's log (`tests/test_interruption.py`). `tests/test_api_server.py` runs a real `Soup.Server` on a
scratch socket; `test_connection.py` drives the connection manager's state
machine with fakes, its remote path included (a `FakeTransport` whose
forward the test kills: the start's word, the lost road, a hello failing
over a live forward, `switch`); `test_sshremote.py` the two ssh argv, each
failure as a code, the local socket unlinked first (a non-socket refused), a
fake `Popen` whose stderr the test writes, the checks on a recorded pid with
no `/proc` and no pidfd (`sshremote.PROC_DIR` and `PS` are the seams: a fake
`ps`, then the real one), a discovery command through the wrapper under the
real shells present (the rest skip), and that the module runs as one
file copied out of the tree; `test_sshforward.py` Collins' word for each
failure and a forward's exit as the transport's `lost`; `test_connections.py` the list in `ui-state.json`
(rule 5's grammar, `find`, `last_connection`, a `command` that does not fit
dropped alone). `scripts/check_connect_dialog.py` is the dialog's form behind
an `ssh` stub on PATH (*Advanced*, Test's argv, Add's row). The by-hand half of PR-3.1
(the connect dialog's Test and Connect against the ssh target of
`~/specs/collins/assets/split-service/ssh-target/`, the forward killed, the
banner and the reconnect) has no e2e check: it needs a container the CI
lacks, and the record of a run lives in the PR. `tests/test_service_imports.py` imports every module of
`collins.service` and `collins.api` in a fresh subprocess and fails on any
`gi.repository` widget library (GLib, GObject and Gio are allowed): the
service must run with no display. `tests/test_client_boundary.py` reads
`window.py` and `app.py` with `ast` (the window is a GTK module the suite
cannot import) and fails if the client does again what the service now does:
the agent-list poller, a transcript read for a /bg handoff, a chat folder,
the archive sweep.

**A passed test's `tmp_path` is removed as it ends**
(`tmp_path_retention_policy = "failed"` in `pyproject.toml`): the suite writes
some 50,000 files, and three runs of them used up /tmp's inodes. A failed test's
folder stays, under `--basetemp` too. So a test never reads another's folder, and
ends every process that it started there: a child of its child as well
(`_end_tree` in `tests/test_proctree.py`). What `tmp_path_factory.mktemp` makes is
the session's and stays with a run at a `--basetemp`; keep it small.

**A process is not its command line the moment it is there.** Its `environ` reads
empty for a few ms after the exec: `tests/procenv.py`'s `environ_of(pid,
program)` waits for both.

**A test that binds a socket where the product would takes `short_runtime`**
(conftest), an `XDG_RUNTIME_DIR` of its own with a short path, removed after it.
One under `tmp_path` is short enough only when pytest's base directory is: past
`SOCKET_PATH_MAX` the product goes to `<tmp>/collins-<uid>/<hash of the path>`,
which nothing of pytest's clears and which is the same place again for the next
run at that base directory. Eight tests of `test_service_main.py` left their
sockets there and failed on every second run at one (`--basetemp` in a session's
scratchpad, a `pytest-N` used again). A test that leaves a file there is an error
now (`_nothing_left_in_the_stand_in`, for every test).

Real ptys are fine in the unit suite: `tests/test_ptyserver.py` spawns
`cat` and `sh -c` children on ptys the server owns and iterates the
default GLib main context by hand (its `pump`), no display, no GTK. Put the
pty in raw mode from the master side (`tty.setraw(master, termios.TCSANOW)`)
rather than with `stty` in the child: the child's `stty` races the first write,
and the line discipline's `^[` echo of an escape then lands in the output.
`setraw`'s default, `TCSAFLUSH`, waits for the tty's write lock, which a child
that has filled the pty holds until it is read: the thread that reads hangs.
Three more that made tests fail under load (2026-12-01): never count the
tty's **echo** as output (the kernel drops it whenever the master is
written faster than it is read, so a 65 KiB line came back as 24 to 70
KiB; count what the child writes, fed in lines under 4096 bytes); never
rewrite a script a spawned shell may be exec'ing (`stage_cli` renames
the new file into place: an exec of a file open for writing is "Text
file busy"); and after seeing a process fact with your own read
(`has_running_command()`), call `record.refresh_process_facts()` before
asserting what the service made of it (`cli_ever_ran`, a `pty` row): a
core with no tracker has no /proc poll, and a settle only sees the CLI
when one happens to land after the shell forked it. `cli_ever_ran` is the
CLI found by its name, so stage one that keeps it (`stage_cli("sleep 300")`,
a `sh …/claude` with a child): one that `exec`s a `sleep` is known, or not,
by whether a read fell in its first millisecond.
**Never compare how many descriptors the process has open.** The whole
suite is one process: a socket or an eventfd an earlier test left in a
reference cycle is closed whenever Python collects it, which can be inside
yours, and an earlier test's thread opens and closes its own. A count then
falls in the middle of a test that leaks nothing (62 against 74, on CI), and
could hide a leak by as many. Take `before = open_fds()` and assert
`opened_since(before) == {}` (`tests/openfds.py`): what is open now and was
not then, by number and target; `paths=True` for code that opens only paths,
which leaves out what a thread opens beside it. A `KeeperClient` a test makes
through `KeeperProcess.client()` is closed by `KeeperProcess.close()`.

Also: `ruff check collins/ tests/ conformance/ scripts/run_conformance.py
scripts/check_conformance_data.py`, CI's own line (it pins `ruff==0.16.4`, rules
`E F W I UP B`, `E402` ignored for `gi.require_version` ordering; UP035 means
`Callable` comes from `collections.abc`).

## Writing an e2e check

**A client that is not local.** No transport makes one before Phase 3,
so a check takes the proof away: `apilink.current().local = False` on
the app's link (`check_local_extras.py`), or a second `SocketLink` that
never calls `prove_local` (`check_drop_upload.py`,
`check_filetree_ops.py`). `apilink.is_local()` is the one reader, so
every gate follows at once; widgets that decided at build time (the
footer) are read on a tab built afterwards. `check_local_extras.py` is
the pattern for anything that would start a program or open the file
manager: it replaces `Gtk.FileLauncher.new`, `Gtk.UriLauncher.new` and
`Gio.AppInfo.launch_default_for_uri` with a recorder before importing
`collins` (an assignment on the GI class; every module sees it), clicks
links of each scheme both ways, wraps `footerapps.launch_app`, stages its
own `ghostty` and footer-app stubs on `PATH` and under a scratch
`XDG_DATA_HOME`, and gives the service a scratch `$HOME` (`start_service
({**os.environ, "HOME": ...})`), so nothing reaches the desktop even
when a gate is broken. A window's actions are `win.lookup_action(name).
activate(variant)`: `win.activate_action("name", …)` without the `win.`
prefix does nothing and makes a "nothing happened" assertion vacuous. So does
`until(lambda: not win.store.pty_running(pty))` right after a raw `spawn`: the
window has not heard of the pty yet. Ask the service, by what the next step
depends on (`e2e_service.core_call("shares_directory", sid, path)`).

**The probe** (D27). A session's logic runs on the service, so a
check never reads a tab's privates: `tab.probe(name)`,
`tab.probe_set(name, value)` and `tab.probe_call(name, *args, **kwargs)`
are the `debug.session.*` requests (a dotted name walks from the
`Session`: `finish_ledger.armed`, `transcript.set_path`,
`host.session_resolved`, `activity.tracker.mark`, `activity.judge.held`),
`debug.screen` / `debug.pty` read a pty's model and process facts, and
`debug.sandbox` calls the sandbox host, the live grants or the core, and
`debug.local {local}` sets whether the service treats the asking client as
local (D60). `e2e_service.drop_local(link)` calls it with False and clears
`link.local`, so both ends agree the client is what an ssh client is (the
service confines its `fs.*` and serves it a file the agent named whole,
D51, which a local client is never served; `apilink.is_local()`
and `app.local` say no); a reconnect proves again, so call it again after
one. `check_local_extras.py` and `check_path_picker.py` use it. The
service serves them only with `COLLINS_DEBUG_API=1` in its environment:
every check sets it in its preamble and `e2e_service.start_service()`
passes it to the service it spawns (a service the app starts never has it).
`debug_patch`, `debug_find_handle`, `debug_spy_writes`, `debug_reach_*`
(client reach: `debug_reach_open_tcp(pty, host, port)` and
`debug_reach_open_exec(pty, argv)` ask the pty's serving client for a
stream and answer a handle; `debug_reach_read(handle)` is what the
session's end saw (its `reason` is a refusal's or a close's),
`debug_reach_write` / `_eof` / `_close` / `_queued`
act as that end, `debug_reach_forwarder(pty)` makes the pty `ready` with a
forwarder that records the routes it is pushed, `debug_reach_routes` and
`debug_reach_snapshot` read back; a program under a session's pty opens
one too, by asking on `reach.sock`: `ASKER` in `tests/test_reach_core.py`,
while `tests/test_reachserver.py` drives the socket's end on socketpairs.
Commands need a kernel that can pin a caller (`reachserver.pins_callers`,
Linux 6.5) and no test may depend on the host's: one that needs commands
allowed patches it True (`Live` through a `COLLINS_E2E_STUBS` file, its
service being a process of its own; an e2e check with
`start_service(stubs={"pins_callers": True})`). `check_reach_chip.py` is the
footer chip's (every `reach.offer` the window sends is read off the link; a
reconnect there stays "over ssh" by replacing `link.prove_local`), and
`check_web_listener.py` is the service's listener on a network with no window at
all, `web_client.Phone` as the phone (what a browser sends, said once for the
checks and the route tests) and every port the kernel's (`collins-web-interface`).
`check_web_sidebar.py` holds the phone's lists to a real window's sidebar, row by
row.
`check_reach_exec.py` is the
whole road, `collins-client` typed in a session's shells and run by the
check's own window, a real box included, and the same with no tab on the
session (`tabless`: a switch, *Stop Client Access*, a `start_session` child);
its `Typed` marks a command's
output and status in the shell's screen; `check_reach_launch.py` is a session
launched able to route, with real namespaces and a stub client that answers
`reach.open` by hand (it skips with exit 77 and the probe's words where
`check_reach_probe.py` does, as in CI's container, so run it by hand after a
change; the stub `reach_probe` hands a service either verdict), and
`check_reach_shell.py` a panel shell opened in such a session's namespace, on the
same terms (the stub `reach_join_plain` stands in for the join where there is no
namespace, or for the launcher with a command of the check's own);
`check_reach_shell_panel.py` is the window's page of such a shell on that stub,
in CI too: the session is made one that routes with `debug_reach_forwarder` and
`debug_reach_holder` (a `sleep` of the check's, killed to end the network, which
the service sees on a 2 s timer), and the window's Network box has to be ticked;
the window's end,
`reachclient`, is tested on a fake link with real processes and, `Live` in
`tests/test_reach_client.py`, against a real service through them. A
`sleep` a test there starts lasts a number of seconds nothing else uses,
`world.nap()`, so it can be found in `/proc` and ended by the fixture. CI's
container has no init, so an orphan there stays a zombie for good: assert
`gone(pid)`, reaped, of a process the test's own process started, and
`dead(pid)` (gone **or a zombie**) of what one of those left behind.
`tests/test_reach_guard.py` kills a window for real: `tests/reach_window.py`
is a program with a real `ReachClient` and a real guard in it, driven by
lines on its stdin, and everything it leaves is an orphan. A `FakeGuard`
(`guards` in `test_reach_client.py`) records what the client tells its guard,
in one list with the signals and the frames, which is what holds the order.
No e2e check can kill a window: the check is the window)
and `debug_tools_*`
are the core's methods behind `debug.sandbox`. A probe answers None with no pty
(before a new chat's Send, after the exit) and raises on a refusal. Keep a
check's assertions as they were: only the call path moves.

**Every check starts its own service.** The service is its
own process, so a check that builds an `App()` calls
`e2e_service.start_service()` right before `App()`: after its scratch
tree, every `COLLINS_*` / `XDG_*` override and the `claude` shim on
`PATH` are in the environment, since the service inherits the environment
it is started with and spawns the shells. The helper runs
`python3 -m collins.service.main --app-id <the check's id>` out of this
checkout with `COLLINS_DEBUG_API=1`, waits for the socket and SIGTERMs it
at exit. A check that drives widgets with **no `App`** behind them and
reaches the service (a PR page's gh requests, a job, the model catalog)
calls `e2e_service.harness_link()` instead: a `SocketLink` to a service
of its own, installed as the current link. `scripts/run_e2e.py` sets
nothing new. Importing `e2e_service` sets `XDG_RUNTIME_DIR` to a short
scratch directory of the check's own (a Unix socket path is bounded at
107 bytes; the user's `/run/user/<uid>/collins/` never sees a check's
id), removed at exit; the service is spawned with `PR_SET_PDEATHSIG` so
a check dying on its deadline takes it along.
Since PR-3.6 every pty is forked by a **keeper**, which the harness starts
itself before the service (`e2e_service.start_keeper`, as the check's own
child with `PR_SET_PDEATHSIG`, so a check killed on its deadline, a
segfault or a SIGKILL takes the keeper and the check's shims with it; the
service finds it on its socket rather than spawning one detached, and
`LiveService(keeper=True)` does the same; both from the main thread only,
since Linux ties `PR_SET_PDEATHSIG` to the forking thread and a worker
thread's exit would SIGTERM the keeper and every session with it). A service's SIGTERM leaves its
ptys to the keeper rather than ending them: `e2e_service`'s `atexit` stops
the keeper too (`_stop_keepers`, by the pid file beside its socket, a
SIGKILL after a bounded wait), so a check's shims never outlive the
check; `stop_service(proc)` followed by `start_service()` on the same app
id is a service restart under the check's sessions
(`check_service_restart.py`, `check_service_restart_tabs.py`), and `keeper_pid()` says who holds them. A
check that wants the keeperless stop sets `COLLINS_KEEPER=none` before
`start_service()`. `_stop_keepers` reaps the keeper as it waits: the check's own
child stays in `/proc` as a zombie until then, which cost every check the whole
10 s of the wait. A watchdog that leaves through `os._exit` still calls
`e2e_service._stop_all()` first, as `check_service_restart.py` does.

**A crash of the machine** is `check_crash_resume.py`: SIGKILL to the service and
then to the keeper (children of the check's own, each pid's command line checked for
the run's app id first), and another `COLLINS_BOOT_ID` for the next
`start_service`. It sets a scratch `HOME`, so that no login profile puts the real
`claude` in front of the shim, since what it is about is a service that starts one
by itself. Two things the harness does differently from life: it starts the keeper
before the service, which on the same boot reads as *another keeper* (`killed`), so
the scenario of a stop by hand lets the service start its own (`COLLINS_KEEPER=none`
in the check's environment as `start_keeper` reads it, not in the service's); and
`COLLINS_RESUME_SETTLE_S` / `COLLINS_RESUME_STAGGER_S` / `COLLINS_RESUME_TAKEN_S`
shorten the resumer's waits, beside the debug API alone. Its shim's transcripts carry
the real time, since a session is told to go on only within a day of its last record,
and it says that it is at work with OSC 9;4, which is how a message is seen taken; its
prompt's text picks how the transcript ends (`wait for it`: the turn over, a background
command out). A plan can also be staged: `interruptions` in the
`state.json` of a service that is not running, `found` now
(`check_tabless_notifications.py`, for what the person is told).
`check_crash_resume_window.py` is the same crash with a window on every session, for
who counts as somebody: it holds the messages back with `debug_patch` of
`resumer.READY_POLLS` until its gestures are done, so none of them races the wait.

**A check ends what it started, however it ends.** `e2e_service` starts the
service and the keeper in sessions of their own, with `PR_SET_PDEATHSIG` and with
`SIGHUP` at its default. The last matters under `nohup`: an ignored `SIGHUP` is
inherited through the keeper into every shell and what it runs, and a hang-up is
all that ends a fake `claude` when its session's shell goes (the shell gave it a
process group of its own, and the keeper kills only the shell's). Checks run that
way passed and left each `claude` running for days. (The runner gives the check
itself a default `SIGHUP` too; run by hand under `nohup`, `check_reach_chip.py`
fails, its window's commands being as deaf.) Start one by another road
(your own `Popen` of the service) and it needs the same three. Behind that,
`run_e2e.py` puts a `COLLINS_E2E_RUN` of its own in each run's environment and,
when the check is over (a pass, a failure, its timeout, a Ctrl+C), gives whatever
still carries it 8 s to go, ends it by pid and prints `left running, ended: …`.
Such a line is a fault to find, not a normal end. Never clean up by a name or a
command line: other sessions run the same checks on the same machine. To look for
leftovers of a check run by hand, put a variable of your own in its environment
and read `/proc/*/environ` for it.

**A patch over a service-side module does not reach the service.** What a
check used to monkeypatch in its own process (`claudemodels.*`,
`prdetail.fetch`, `practions.perform`, `prstatus.gh_json`) it hands to
`start_service(stubs={...})` / `harness_link(stubs=...)` as JSON records;
`scripts/e2e_stubs.py` applies them inside the service (only under the
probe's flag), re-reads the data on every call (`e2e_service.
update_stubs` restages a step's detail) and records every stubbed call to
a file `e2e_service.stub_calls()` reads. A constant to lower on the
service is `debug.sandbox` with target `core` and name `debug_patch`
(`check_composer_paste_back.py`'s piece limits); the tools' dispatcher is
`debug_tools_list` / `debug_tools_dispatch` the same way.

**A server that does not list a family.** `start_service(stubs={"caps_drop":
[cap, ...]})` takes those caps out of the hello and answers their requests,
family forms, blob kinds and uploads `unknown`, recording each as a `refused`
stub call. `check_server_families.py` is the pattern: a process per family, a
few at a time (a window builds from the hello it finds), its `SURFACES` table
asserted gone there and shown in a run that drops nothing, so a "hidden" cannot
pass vacuously. `stubs={"refuse_subscribe": 2}` is a first subscribe refused and
the reconnect's after it (the number is how many),
and `"legacy_hello": True` beside a `caps_drop` is a pre-family Collins service
(no `implementation` in the hello, `service.restart` still served). The stub
otherwise keeps `implementation`, so a service with every family dropped is not
read as one. That run also walks the road on a faked hello, one that lists every
family and then one that does not, since whatever a window builds from one hello
must follow the next. What nobody asked for counts as well: the `sandbox` event
with the probe's verdict comes from a service that does not list the family, late
or early by how long bubblewrap takes (a slow `COLLINS_BWRAP` holds it back until
after the dialog), and the window has to drop it. The `upgrade` run takes it for real: `stop_service` and
`start_service` under the window, the panels back with no reopen.
`scripts/stub_server.py` is a whole Level 0 server, for looking at the window by
hand; it prints what it refuses.

**No check uses the login of whoever runs it.** Importing `e2e_service` points
`COLLINS_USAGE_FIXTURE` at `scripts/e2e_usage.json` and
`COLLINS_CLAUDE_CREDENTIALS` at no file (`leave_the_login_alone`), in the
environment the check and its service share: 68 checks named neither and asked
Anthropic for the usage of the dev box's own account. A check about a login names
its own credentials before that import and is then given no fixture
(`check_welcome.py`). The one check that builds an `App()` without the harness
(`check_remote_connecting.py`) names neither: no service ever starts under it, and
only a service asks Anthropic anything. `tests/test_run_e2e.py` holds all of them
to it.

**What the window drops is freed: the `check_widget_leak*.py` checks over
`widgetleak.py`.** The module is the harness (the app, how a widget is followed,
the two readings, `PENDING`) and no check copies any of it; a check is its
scenarios and `run(…)`: `check_widget_leak.py` (the sidebar, the git page, and
what closes nothing), `check_widget_leak_panels.py`, `check_widget_leak_tab.py`.
One that reads over 75 s in CI is split again: its own watchdog is at 112 s and
neither that nor the rounds move. One scenario per way
a widget tree goes, each with a warm-up and three rounds. Run one alone by its
name; `--strict` empties `PENDING`, the scenarios whose leak is known and not
fixed (their other assertions count all the same). **A pending scenario that is
green fails the check** ("… is green: take it out of PENDING"), whichever change
made it so: both readings and all it asserts itself, in every round of the run.
Short of that it stays, and the line says what it lacks (`freed after
collections; N named objects still need the collector`, `green in 2 of 3
rounds`); one that is green in some runs only is a finding to report. Two readings, the collector
off from before the closing gesture: by reference count (the scenario's `TOPS`
have to be gone) and after full collections (everything has to be). To add one:
a generator `name(win, tracked, n)` in `SCENARIOS` and its `TOPS`, that opens,
says what goes (`tracked.track_tree(root)`, `track_plain` for a helper that is no
GObject), calls `gc.disable()`, makes the gesture, sets every local that still
names something of it to None and yields `DROPPED`; what it does after that runs
once the readings are taken. **Follow a widget by `GObject.weak_ref` and never by
`weakref`** or a count of `gc.get_objects()`: a wrapper goes while its widget
lives, and the check would pass on what leaks. A local, a closure's cell or a
traceback of the check's own is a holder too. Four scenarios of `check_widget_leak.py` close
nothing of the window's (`ALONE`: no rounds, never in `PENDING`). `weakly_live`
holds `collins/weakly.py` to the PyGObject it runs on. `gutter_live` holds
`collins/sourcegutter.py` to the GtkSourceView it runs on: a drawn view is freed,
and a moved one has its gutter back; a control prints whether this version of the
library leaks at all. `collector_free` has the collector free a list box with a
`weakly` handler on its own `row-selected`, and a container with one on a child's
`destroy`, in processes of their own that may crash; its control, a plain
function on `destroy`, prints whether that does here.
`menu_open` runs in a process of its own too, which may hang: a hunk's or a gap's
menu open while a reload, a switch of the layout and a close take away what it
was opened on; `check_widget_leak_panels.py` has one of its own, for a footer
chip, a node of the stack rail, the PR page's button and an attachment. The last line is
`weakly.dead_calls`, the handlers called after their owner had gone: a `True` (the
emitter was still in a window) wants an explanation, since it is also how a
helper that nobody keeps (`weakly.keep`) looks.

**The harness owns the service, never the window.** `start_service` replaces
`connection.spawn_service` in the check's process with a refusal. Without it
the window's connection manager, which looks again a second after its link
is lost, spawned the *installed* `collins-service` whenever the check's own was
gone with the main loop still running: a watchdog's `_stop_all()` did it every
time, and that service adopted the check's ptys, started a keeper for them and
outlived the check. A refused start is a failed one to the manager: it retries
on its backoff and finds the service the check starts next. Each refusal
moves that backoff on (1, 2, 5, 10, 30 s), so stop and start the service
without yielding to the main loop in between, or allow for the wait.

**Two checks own the process boundary.** `check_service_survives_client.py`
starts a session, SIGKILLs the app, starts a second app on the same service
and opens the running row (the screen compared with `debug.screen`);
`check_archive_running.py` holds an archived row in place until its CLI has
exited, and `check_archive_stops.py` everything else a session put away does
(who is asked, what is ended and what is not, trashes, the one notification),
`check_archive_agents.py` having the background agents, off a list of agents that
is a file of the check's (a touch in the scratch home's `~/.claude/jobs` wakes the
service's look at it); `check_detach_reopen.py` covers detach, the running row, reopen on attach,
*Stop Sessions* (`service.status.ptys` empty) and `open_tabs` surviving a
relaunch. `check_panel_survives.py` has the panel's shells across all of it (what
is left running in one is a single process, its `ticks` or a `sleep`, never a
shell's loop: *What bash does around a command*, below). `check_tabless_tools.py`
has what the agent does in them with no tab: the tools through the real shim, the
row's `ShellMark`, and the terminal the next tab has in front (it counts
`reveal_panel_shell`, so "once" is asserted and not only seen);
`check_terminal_tools.py` has the same tool with a tab. A check that needs the service's own files finds them where
`api.server` says: `api.sock`, `service.lock` and `local-proof` under
`$XDG_RUNTIME_DIR/collins/<app id>/` (the helper's scratch runtime dir).

**A write's outcome lands a moment later.** A `state.set`, a `store.flags` or a
`notify.post` is optimistic in the mirror and answered by the service over
the socket: the reply and the event land on the main loop afterwards, so a check that reads the outcome off disk
(`AppState().get_setting`, `state.json`), off a mirror (`center.rows()`,
a green row) or off a tab (`session-resolved` from a probed
`host.session_resolved`) pumps first: `e2e_service.settle()` (150 ms,
then until nothing is pending) or `wait_until(predicate)`. Never loosen
the assertion; wait for it. **A `call` can overtake a mirror's write.**
The mirrors write with `send` on the primary WebSocket and `call` rides
the sync channel; nothing orders one connection against the other, so
a check that stages state through a mirror (`win.state.set_*`) and then
makes a request that acts on it (`_forget_transcript`'s `store.forget`)
waits until the service holds the staging first (`wait_until` on
`AppState()` read from disk): `check_sandbox_policy.py`'s `forgotten()`
flaked on CI without it. **Never `call` from the link's own I/O thread**
(`SocketLink.call` raises there): a blocking `call` is for the main thread
or a worker thread, never a callback the link's thread runs. A check that must observe a transient reads
it with nothing pumped where the code sets it in the call (the clone dialog's
box, locked inside `_start_clone`): even a bare pending-pump can land a fast
fake clone's finish first, which failed half the first attempts on a fast
runner. A verdict or anything else that arrives as a reply is waited for on
the verdict itself: a fixed wait reads the old word on a slow one.
**Wait for the last word, not the first.** One act can be several events, each
true as it is sent: *Use this size* moves the role at the grid of the moment
and the grids follow, one per step of the banner's slide, so
`check_two_clients.py` read a true but older size when it waited for the role
alone. Wait for the whole of what is asserted, and never take a `call`'s
answer (the sync channel) as a sign that the events of the same moment have
landed. **A prompt typed for a session has two speeds**: `takes_prompt` needs
the service's recorded `agent_running`, read at the attach and when the
foreground flips; a read that falls between the shell's fork and the exec of
`claude` says no, and the next is the 2 s process poll. A row then follows the
store's 2 s debounce, so Send to row is about 2.6 s or about 4.4 s
(`check_new_chat.py`'s `once` waits for the row). The keyboard moves into a new
tab after its first layout, 0.1 s idle and 2 s on a crowded machine, so a
check that asserts the focus waits for it too.

**Measure a flake under Xvfb, pinned.** Behind the headless GNOME Shell
`check_tabless_prs.py` passed 19 of 19 at a load average of up to 90; under Xvfb
with no `XDG_RUNTIME_DIR` (CI's shape), `taskset` to four cores with two busy
loops on each, it failed 5 of 26. Run before and after at the same time on
different cores, and hold the race open in the check for the proof.

**Not yielding holds an event back.** The main loop is what takes a `pr` event
(any event) in, so a step that does not `yield` keeps it in the socket, while a
`call` is still answered. Read the service's side off `state.json` meanwhile
(`on_disk()` in `check_tabless_prs.py`) and assert first that it has what the
window has not, or the case proves nothing. In the unit suite,
`test_remote_prs.py`'s `Wire.hold` / `release()` is the same.

**A stand-in leaves when the check lets it.** One that takes 3 s to go, where the
product makes a CLI go after 3 s, is a race with the product
(`check_archive_running.py`). It waits for a file the check writes, and the
product's own budget is widened meanwhile (`debug_patch`), except where being
forced is the subject.

**What bash does around a command.** Five things that failed checks a few times
in a hundred, all seen in `strace`:
- A bare loop's shell is itself in front between two commands, which reads as
  nothing running. In a subshell too, a Ctrl+C that finds the next `sleep` forked
  and not yet exec'd ends nothing: that child still has bash's handler, the exec
  drops the signal, the `sleep` exits 0 and the loop goes on (11 of 296). What a
  check has to end is one process.
- An interactive bash's first children are its rc file's, gone a moment later
  (`/proc/<pid>/comm` with them). Look for the child you started by its name.
- The prompt hooks of `vte.sh` hold pipes open for up to 14 ms after a command's
  last line. Wait for a descriptor to go before asserting that nothing but the
  terminal is open: one that was inherited stays.
- The prompt can be on the page before what the window paints there (a note, a
  history), since the window paints once the service has said that the shell
  runs. Wait for the painted text, not for the `$`.
- A bash with a job in front is in `wait()` for it. Hang up both, and a bash that
  is slow to its own signal reaps the job first; the group is then gone, unless
  the job had a child just then, which goes to whoever takes the orphans. A test
  about a zombie nobody reaps needs a parent that never waits
  (`_agent_that_never_reaps` in `tests/test_ptyserver.py`).

**A launch that is not up after a wait may be one that never comes up.** Look at
its processes before touching the wait: `check_sandbox_policy.py`'s 3 to 5 s were
ample (a launch took 0.11 s at a load of 39), and the launcher stood in
`anon_pipe_write` for good. A new pipe holds 64 KiB only until the user has some
1000 of them (`/proc/sys/fs/pipe-user-pages-soft`) and 8 KiB from then on, which
a machine with many sessions, or a few suites at once, reaches. So never write to
a pipe that nobody reads yet, in the product or in a test.

**"Cannot initialize inotify: Too many open files" in a check's log** means that
the run says nothing: the user is out of inotify instances (128,
`/proc/sys/fs/inotify/max_user_instances`), which several suites at once use up,
and no file monitor of that run ever fires. What waits for a new transcript then
fails (`check_welcome.py`, "both untitled sessions are titled"). Look for the line
before looking for a race.

**A shell asked for as the agent restarts can be in the old namespace.**
`reach.restart` answers before the CLI has left, and until then the session is
`ready`. `check_reach_shell.py` asks on while the last one is in the old one or
could not join.

**`agent_running: false` is not yet `takes_prompt: false`.** When the CLI goes, the
two can come in an event each, with a synced write of the state between them. Until
the second, the old `takes_prompt: true` stands and passes for the next CLI's box.
Wait for `takes_prompt` itself to fall before waiting for it to rise (`_restart` in
the kit's `checks/reach.py`).

**Every answer that a text is made of.** The clone dialog's note waits for the
list, for the service's gh and for the destination, each asked apart, and a
`Gtk.SearchEntry` says what was typed a second time after its own delay, which may
have the widget ask again. Wait for all of them, and look again after the wait
(`await_destination` in `check_clone_repo.py`).

**The first layout is not the layout.** A `GtkSource.View` gets its height a
beat after its first allocation, so for a moment every hunk of a diff is its
header alone and what belongs far below the fold is in sight. Anything the
product does for "what is in sight" on a timer after a load may run then:
`check_git_page.py` asserted that a gap below the fold was not measured yet,
and the 60 ms scroll settle sometimes measured it first. Arrange the check so
that the thing is out of sight in both layouts (a shorter window), and assert
what was asked for as well as what has landed.

**"Not yet" needs the timer held.** A check that types, pumps, and asserts
that a debounce has not saved yet races the debounce: `settle()` pumps for
100 ms and then ends what it is in, and one frame drawn in software on a busy
machine took 2.7 s. `check_git_prefs.py` failed that way in 8 runs of 13 (four
busy loops a core), at both places it said so. Its `SettleTimer` stands in for
`prefs.GLib` and holds that one wait until the check lets it run. The real timer
still runs once, for the save it ends in: wait for that save (`wait_until`), not
for a time.

**A check ends with `e2e_service.clear_scratch(E2E)`**, never with a bare
`shutil.rmtree`: the service saves while it stops, so a tree removed under it
ends a passing check on a `FileNotFoundError` traceback, or comes back with
one file in it and stays in /tmp. (A check that unmounts first registers its
own removal with `atexit` before it imports `e2e_service`, so that it runs
after the stop.)

Copy `scripts/check_new_chat.py`'s preamble rather than retyping it. The
essentials, all of which are read at import time somewhere in `collins`:

```python
E2E = tempfile.mkdtemp(prefix="collins-x-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"  # unique; 'r' since ids can't start with a digit
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"        # write "{}" to it
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"                  # NOT optional: else the app reaps the user's chats
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"              # the service sweeps uploads by the sessions it knows; never isolate by HOME alone
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
```

Seed `config/collins/state.json` with `{"settings": {"welcome_seen": true,
"gh_welcome_dismissed": true}}`: the first-launch welcome dialog otherwise
opens over the window under test, and CI's container has no `gh`, so the
"better with the GitHub CLI" card appears a moment after launch — a dialog on
top makes `grab_focus()` inside anything below return False with every
ancestor looking healthy (libadwaita shadows the lower dialog by clearing
`can-focus` on its bin). `win.get_visible_dialog()` names what is on top.
The card also costs time where nothing asks for the focus: drawing it in
software GL holds the main loop, so a fixed wait beside it runs out
(`check_attach_redraw.py` failed two of three CI runs that way). A box with
`gh` signed in never shows it, so the failure is CI's alone; a `gh` stub on
PATH that exits 1 brings it back. `tests/test_run_e2e.py` fails on a check
with an `App()` and no seed; `check_welcome.py` alone has none, replacing
`ghwelcome.maybe_show` instead.
Set `"title_model": "none"` too unless the check is about titling, or the
app spawns headless `claude` runs against your fake sessions.

Then `sys.path.insert(0, repo_root)` **before** importing `collins`, or the
system-installed copy under `/usr/lib/python3/dist-packages` wins and the
methods you just added "don't exist". Give the script its own deadline
(`GLib.timeout_add` + `os._exit`): an exception inside a GLib callback is
swallowed and the app runs forever.

Sidebar headers need staging: put a `claude` shim on `PATH` first (CI
has no real `claude`; a dev box does). **No check types a command of its
own** since PR-3.0: the service assembles every agent command from its
own `claude` (the `spawn` request has no `command_override`), so a check
or a unit test that wants a session's command to sleep or to exit stages
a `claude` that does (`check_notifications.py`, `check_root_name_links.py`;
`tests/test_core.py`'s `stage_cli`, which also answers `agents` with
none so a resume's background-agents probe does not wait). The service
looks it up on its session environment's PATH, which starts with the
check's own PATH entries. A group the sidebar
never showed starts collapsed (`AppState().set_group_expanded("proj:<name>",
True)` before `App()`), and the Favorites header exists only once something
is starred.

**A window shows one session tab** (`collins-terminal-tab`), so a check that
opens a second one loses the first: hold on to the session (its id, its pty in
`store.agent_ptys()`), not to the tab, and open it again to go on. A probe on
the tab put away answers "the connection is closed". Only a check about an open
tab that is not in front, as a kept one is, sets `MainWindow.SINGLE_SESSION_TAB
= False`, with a line saying which mechanism it holds. The pass runs in an idle
after the selection moved, so a tab opened in the background in that same turn
goes with it, and a switch flipped off in that turn comes too late for it:
yield first. A session the check started bare and never typed into **ends** at
the switch: type into it first when it has to run on.

## The claude shim

**`PATH` is the login shell's to order.** The service overlays `$SHELL -lic
env` on its own environment, and a profile that puts `~/.local/bin` in front
puts the real `claude` in front of the stub: it then runs on the user's login
and leaves its transcripts in `~/.claude/projects`. Being first in the check's
`PATH` does not save the stub: the shell starts from that `PATH`, and only what
the shell's own lacks is put back in front. A profile that adds the directory
only when it is missing is harmless until a check takes it out of `PATH`:
`check_welcome.py`'s relaunch did, and every run on such a machine had its login
repair done by the real CLI (never in CI, which has none). A check that starts
no session gives its service `SHELL=/bin/false`, which captures nothing
(`check_welcome.py`, `check_welcome_cli.py`). To see it, run the check with a
scratch `HOME` whose `.profile` does this and whose `~/.local/bin/claude` logs
its argv. Ubuntu's stock `.profile` prepends always, and there
`check_new_chat.py` starts its sessions on that `claude` too.

A stub `claude` that the tab spawns and types into must:

0. Answer `--help` first of all, and leave: the service runs it as it starts,
   and before a fresh launch if it has no answer yet, with no terminal, to see
   whether the CLI takes `--session-id` (`Provider.supports_session_id`; in the
   unit suite only one staged under pytest's base temp is ever asked,
   `tests/conftest.py`). A stub that sleeps there holds a launch for 2 s, one that logs its argv logs a run the check
   doesn't expect. Print `--session-id` when the stub writes a transcript (see
   3); print nothing and it is an old CLI, whose session is bound by its folder.
1. `tty.setraw(0)` before reading stdin — `inject_prompt` sends text and a
   lone `\r`; cooked mode turns it into `\n` and a loop waiting for `\r` never
   ends. The real CLI raw-modes stdin too (even `claude agents --json` does,
   which is why every helper spawn in the app uses `stdin=DEVNULL`).
2. Draw the idle prompt as `❯` followed by **U+00A0**, not a space:
   `Provider.takes_prompt` keys on the no-break space. Copy the bytes from
   `check_new_chat.py`; a retyped space makes `takes_prompt()` False forever.
   Draw it at the start of a row (`\r\x1b[K` first), as the CLI does. The
   service types the command as soon as the shell is spawned, so a shell slow
   to start finds the line waiting, already echoed; `/bin/sh` (dash) then
   prints its `$ ` and starts the shim on that same row. `$ ❯` is no empty
   box: `takes_prompt()` is False for good and no prompt is ever sent
   (`check_start_session_headless.py`, 3 starts of 20 on a loaded machine; a
   `SHELL` that sleeps 0.4 s before it execs `/bin/sh` does it every time).
   bash echoes the line again, so it doesn't show there, but bash has its
   own way to it: a command typed after a line Collins painted (a refused
   worktree's retry) ends one row too high when bash reckons that prompt and
   command fill their rows exactly, and the `❯` stands in front of the
   command's own tail. Only the length decides, so a scratch name with three
   underscores, dropped from the app id, failed `check_start_session_worktree.py`
   once and every time that length was forced. The `\x1b[K` is what cures it.
   An error the provider looks for at the start of a line (`Error creating
   worktree:`) needs its own row for the same reason: print a newline first.
3. Write a transcript under `COLLINS_PROJECTS_DIR/<encoded cwd>/<uuid>.jsonl`
   so the tab's resolver binds (the directory name is the cwd with every
   non-alphanumeric character replaced by `-`; filenames must be UUID-shaped
   and the file must carry `cwd`, `timestamp` and a user message). **The uuid is
   the one after `--session-id` on its command line**, or the session never gets
   its id; a uuid of the stub's own is for an old CLI:

   ```python
   sid = str(uuid.uuid4())
   if "--session-id" in sys.argv:
       sid = sys.argv[sys.argv.index("--session-id") + 1]
   ```
   A fork (`--resume O --fork-session --session-id F`) writes `F.jsonl`, a copy of
   `O.jsonl`, at its first prompt, and never touches O's.
   The real CLI writes it at the first prompt, and **a new session nothing was
   sent to is given none** (`Session._nothing_sent`). A stand-in that writes
   its own as it starts needs a key from the check first:
   `tab.feed_child_text("\x7f")`, a Backspace in an empty box, right after the
   start.
4. Log `' '.join(sys.argv[1:])` if the check asserts on the launch argv — and
   derive the expected string from `titles.headless_argv` / the provider
   rather than matching `-p --model X` (the empty `--tools ""` shows as two
   spaces).
5. `sleep` forever if the tab should read as busy; exit if it should not — a
   `sleep infinity` descendant keeps the process poll marking the session
   busy for as long as the tab is open.

6. Draw what it is sent, and an empty box after the `\r`, when the check waits
   for a first prompt to be in (`tab.prompt_owed()`). The service says so with
   the facts it sends once the screen has settled, so a stub that swallows the
   keys leaves the prompt owed for good (`check_reach_chip.py`: three waits of
   15 s, each run out).

**A wait that runs out must not be silent.** One whose condition never comes
true costs its whole budget in every run and hides that what it guards is not
held; the check still passes until it meets CI's 120 s. The `wait` of
`check_reach_chip.py` fails the check by its line.

Driving a close: a shim whose `agents` subcommand prints `[]` and otherwise
`exec sleep 300` reads busy and dies on Ctrl+C. To exercise busy==0 paths on
a tab running a real CLI, kill the foreground process group
(`os.killpg(os.tcgetpgrp(pty_fd), SIGKILL)`), not the shell.

## Headless probe traps

- `win.activate_action("name", …)` silently does nothing on a `MainWindow`:
  `Gtk.Widget.activate_action` shadows `Gio.ActionGroup`'s. Spell the group:
  `win.activate_action("win.name", variant)` (returns True when dispatched).
  A `SimpleAction` a previous context menu left disabled also no-ops.
- `widget.has_focus()` is False under a headless compositor even for the
  window's focus widget; assert `root.get_focus() is widget`. Entries report
  focus on their inner `GtkText`. So `not widget.has_focus()` holds there
  whatever happens (it is False in any window that is not active): a "never
  takes the keyboard" check gives the keyboard to what a user would have it
  in, keeps `held = win.get_focus()`, and asserts `win.get_focus() is held`
  afterwards, and `broken_links(held) == []` (`scripts/e2e_focus.py`) for
  where Tab starts. `Told(widget)` there says whether it heard of the keyboard
  since it was last realized, which is all a VTE's input method goes by. A
  dialog left on top hides the same fault in an active window, by refusing the
  grab: the gh card did for `check_terminal_tools.py` in CI, and the welcome
  for `check_show_diff.py`, whose seed went to a config dir its import of
  `check_git_page` had since moved (that import sets `XDG_CONFIG_HOME`: seed
  after it, and assert first that the agent really has the keyboard).
- A check that moves widgets passes here and fails in CI when the outcome
  hangs on whether a queued `GLib.idle_add` or the next frame is first. Force
  both: `with landings(win, first, *modules)` for `first in ORDERS`
  (`scripts/e2e_focus.py`) keeps the modules' idles and runs them before the
  frame or after it; `frames(win)` waits for painted frames, not for time.
- GTK 4 has no way to make a key event. `scripts/e2e_keys.py`'s
  `open_keys(win)` has the display send one: the X server (XTEST over libxcb, so
  nothing the CI image lacks), or the headless wrapper's own GNOME Shell over its
  private bus. `focus()`, `press(keyval, ctrl=False)`, a settle. None on any other
  Wayland display, where a check asserts what it can without; watch for the key
  with a capture controller on the window, or a lost key passes for one that did
  nothing. A check that needs a person at the keyboard uses these: a call of the
  handler, or a write to the pty from another client, goes round the code that a
  key goes through (`check_crash_resume.py` passed for as long as typing in a
  window did not hold the message back; `check_crash_resume_window.py` has keys).
- `GLib.idle_add` at default-idle priority never runs under CI's Xvfb (the
  frame clock never idles). Landings that reset gates must be
  `PRIORITY_DEFAULT`; checks must not assert on cosmetic idle settles.
- Setting the clipboard right after `present()` under the headless GNOME
  Shell is dropped silently (Wayland needs a recent input serial). Retry
  `set_content` every ~50 ms until `clipboard.is_local()`. Under Xvfb it
  always takes, so the flake is local-only. A text buffer's **selection**
  goes the same way: it claims the primary clipboard, the compositor takes
  the claim back, and GTK drops the selection within a second. The three
  assertions of `check_git_page.py` about a line selection that outlives a
  reload fail on a dev box for that and pass under Xvfb.
- To answer an `Adw.AlertDialog`: `dialog.emit("response", "<id>")` runs the
  handler but does not close it — follow with `dialog.force_close()`. An open
  Adw dialog also swallows a window's close attempt.
- `Adw.TabView` pages that were never selected are unmapped and measure 0;
  a `Gtk.Stack` stands in for one in checks (`check_panel_bg_tab_width.py`).
- A `Vte.Terminal` widget that finalizes SIGHUPs its child; holding a Python
  reference keeps the child alive with no window. Assert on a `weakref`, not
  the pid.
- To read a sidebar context menu without compositing, stub
  `SessionSidebar._popup_menu` to capture the `Gio.Menu` and walk its
  sections (`get_item_link(i, Gio.MENU_LINK_SECTION)`).
- A scratch `HOME` is never isolation on its own: with the user's
  `XDG_DATA_HOME` inherited the service reads the scratch home's "CLI
  projects directory", the orphan-uploads refusal does not fire, and the
  sweep runs against the user's real uploads root. Set
  `COLLINS_UPLOADS_DIR` (and `COLLINS_PROJECTS_DIR`) whenever `HOME` is
  redirected.
- Real-CLI probes: copy `~/.claude.json` into the scratch `HOME` so folder
  trust resolves (headless `-p` skips the trust gate and proves nothing);
  scrub `CLAUDE_*` from the environment (an inherited
  `CLAUDE_CODE_CHILD_SESSION` turns transcript saving off); a probe that posts
  `/model` rewrites the user's `~/.claude/settings.json` default — restore it.
- `with-headless-display.sh` swaps the Wayland display and leaves the
  command on the user's session bus. Synthesizing input through
  `org.gnome.Mutter.RemoteDesktop` on that bus types into the user's live
  desktop. Connect to the headless shell's own bus (read it from the
  shell's `/proc/<pid>/environ`) and refuse to run on the session bus; the
  capture-screenshots skill has the recipe. Prefer in-process synthesis
  (`feed_child`, `paste_text`, emitting the signal) when real events are
  not the point.
- Real-CLI probes that must run side by side: `scripts/spike_split_common.py`
  makes a throwaway `HOME` per probe (copies of the login and the config,
  the work directory pre-trusted), refuses when the token is close to
  expiring, and leaves the CLI with Ctrl+C Ctrl+C. `CLAUDE_CODE_NO_FLICKER`
  picks the CLI's mode (`0` classic, `1` fullscreen); unset, the account's
  server gates do, so a fixture always sets it.
- Long inline shell pipelines are refused by the worktree guard; put probes
  in a scratchpad `.py`/`.sh` and run them with `PYTHONPATH=<worktree>`.
- A check that needs only a terminal, not the app:
  `scripts/check_termstream_answers.py` builds a childless `Vte.Terminal`
  in a bare `Gtk.Window` (no `App`, no scratch tree) and compares
  `collins.service.termstream`'s answers with what VTE commits. It reads
  VTE's answers up to a sentinel (`CSI 5 n` fed last; its `CSI 0 n` is the
  last commit), so nothing waits on a timer. `get_cursor_position()` counts
  rows from the top of the buffer, not the screen: take a fresh terminal
  before comparing a cursor. It also reads the published terminal
  contract, `docs/api/terminal.md` (`--table PATH` names another copy):
  `scripts/termcontract.py` (GTK-free) parses the page's three tables in
  the page's own notation (`CSI ?61;1;21;22;28c`, a `<name>` placeholder
  per value the row explains, `\|` for a pipe), and the check holds every
  answered row to VTE (one reply, matching the row's pattern, each query
  placeholder tried with a few sample values and every OSC query with both
  terminators) and to the filter (the same reply, the query stripped),
  every silent row to no answer from either, and every pass-through row to
  the filter forwarding it untouched; and it fails when a query of its own
  table is not a row of the page. So a change to the page's bytes, or to
  the filter's, fails here, and a row that does not parse fails
  `tests/test_api_reference.py` first. The page is MIT and written from
  the spec and from measurements, never from `termstream.py`: when the two
  disagree, measure VTE before deciding which is wrong.
- `scripts/check_termscreen_parity.py` holds a real VTE to the termscreen
  goldens (`tests/fixtures/streams/*.golden.json`): rows, cursor, every
  drawn cell read one at a time through `Vte.Format.HTML` (a row-level
  HTML read folds faint into a colour only for its first run), the dim
  tail and the grammar's reads. `--write` regenerates the goldens from
  this VTE; the unit suite then holds the model to them. It converts
  VTE's buffer-relative cursor row by homing the cursor with origin mode
  off and reading where it landed. The recorded fixtures were made from
  a neutral directory in an isolated `$HOME` (the terminal-tab skill's
  "Re-recording"), so no path of the user's is in them; a test pins that.

## CI

`.github/workflows/ci.yml`: `lint`, `verify-versions` and `docs` (the
VitePress build of `docs/`, so a page that Vue can't compile — a `<word>`
outside a one-line code span — fails the PR rather than the deploy after
the merge) on the bare runner;
`test`, `e2e-shard (1)` … `(5)` (`xvfb-run … scripts/run_e2e.py
--timeout 120 --shard N/5`: the suite, every tab and panel shell on the
service's pty server over the socket of a service each check starts;
60-minute job cap each),
`packaging` and `ppa-source
(resolute)` inside the resolute CI image; `ppa-source (noble)` in the noble
packaging image; `rpm` in the Fedora image. The e2e suite runs as five
parallel shards dealt out by measured time (the `CHECK_SECONDS` table in
`scripts/run_e2e.py`; a check the table lacks is dealt in at a default
weight, so a new check needs no registration, and a stale name fails
`tests/test_run_e2e.py`). A bare `e2e` job fans the shards back in — it is
the name the main-branch ruleset requires, so it must stay. The shard jobs
`needs: image` and show up **after** the first `gh pr checks --watch` may
have exited green — keep watching until the `e2e` row is listed and
finished (`python3 scripts/wait_pr_checks.py <pr>` does, and also returns
when GitHub leaves a finished job's status at `in_progress`, which
`--watch` never does: `collins-packaging-and-ci`). A check that hangs is one that needs more than 120 s; a shard
passes in about a minute. When a leg drifts or a check changes, the
`balance-e2e-shards` skill refreshes the weights from a run's logs and
previews the deal. On a dev box the whole suite is
`python3 scripts/run_e2e.py` under the headless wrapper;
`scripts/check_attach_redraw.py` is about the tab's client terminal on the
service's pty (a second VTE attaching to a running pty is redrawn from the
service's model, scrollback and colours compared, and the redraw guard's
sentinel answer is shown never to reach the pty; `COLLINS_ATTACH_RECORD=<file>`
writes the first client's stream for a replay through the model and a VTE
outside the app). `scripts/probe_server_backend.py` (headless, no quota) is
the pty client's probe set: a flow-control redraw's sentinel never
reaching the pty, the guard's watchdog and a failed attach, a NUL commit,
two attaches back to back, the mouse coalescer under random streams.
Reproduce a shard (or, without
`--shard`, the whole suite) on any machine with Docker:

```bash
docker run --rm -it --init -v "$PWD:/src" -w /src ghcr.io/episode6/collins-ci:<tag> \
  xvfb-run -a -s "-screen 0 1920x1200x24" python3 scripts/run_e2e.py
```

(`--init` matters for the unit suite: as pid 1 a proctree test fails.) The
tag is in the image job's step summary of any recent run.

Related skills: `capture-screenshots` (the launch/staging recipe these checks
share), `collins-gtk-sharp-edges`.

## The conformance kit

`conformance/` is the kit that holds a server of the published API to
`docs/api/` (server-side spec §3.6): MIT like the pages, Python 3.12 and the
standard library alone, importing `collins/api/protocol.py` by path and
nothing else of Collins. **Clean room:** nothing under it reads, quotes or
paraphrases `collins/service/`, `providers.py`, `activity.py`,
`sessions.py`, `transcript.py` or `proctree.py`; its checks are written
from the four pages, and where a check would need something the pages do
not say, that is a finding about the pages, not a licence to read the
code. Its fake claude (`conformance/fake_claude.py`) draws the input box and
writes the transcript from the appendix of `sessions.md` alone, so the
appendix is what the kit tests.

```bash
python3 scripts/run_conformance.py                       # a scratch service of this checkout, every level and claimed family
python3 scripts/run_conformance.py --skip-family sandbox   # the CI job's shape (no bwrap)
python3 scripts/run_conformance.py --service-only        # a service to run the kit against by hand
python3 -m conformance <socket> [--level N] [--family F] [--only GROUP] [--replay]
python3 -m unittest discover -s conformance/tests -t .   # the kit's own tests (stdlib unittest)
```

`scripts/run_conformance.py` (GPL) is the Collins side: a scratch tree with
a scratch `HOME` (the fake writes `~/.claude/projects/...`, which is then
the service's projects directory), the fake installed as `claude` in a
directory `claude_cli_path` names and first on the service's `PATH`,
`COLLINS_KEEPER=none`, the service through `e2e_service.start_service()`,
then the kit as a subprocess. The real `claude` is never started; the
title and icon runs are off in the scratch state. The kit's groups: `level
0` (the wire), `terminal` (a probe inside a `shells` pty, or the fake's
`probe` prompt: every query of `terminal.md`'s tables, the redraw, the
active client, every published scenario's capture and cursor against VTE's
reading), `sessions` (the fake: takes_prompt, busy's two roads, one
finished per turn, the bind, switch, die, close), `level 2`, `families`,
`client reach`.

**The `client reach` group** (`kit/checks/reach.py`) holds rules 1 to 11 of
the sessions page's *Client reach* with two clients: the offers and the commands
on a fake session launched plainly, the connections on another launched able to
route. `kit/reach.py`'s `ReachEnd` is a client's
end: it offers, reads the opens, answers with bytes and a status of the
check's choosing, notes every frame that breaks a rule, and runs nothing.
What asks is `collins-client`, run inside the session by the fake (its probe
commands `L`, `S`, `I`, `C`, `U`, `K`: `kit/probe.py`'s `Program`), since the
page describes that way of asking; the words are informative, so a server
without the program is skipped, unless `--collins-client` is given, as
`run_conformance.py` always does: there a missing program is a fail. Without
`reach-exec` in the hello the command checks are skipped (a kernel before
6.5, `reach_exec` off), and `--require-cap reach-exec` makes that a fail:
`run_conformance.py` passes it by the kernel's own version (`required_caps`),
never by `reachserver.pins_callers`, whose wrong False is what it is there to
catch. So a run with that stub fails on a new kernel, as it should. A client a
check needs for a while is `Reach.guest` (or `join` / `leave`), which keeps its
`ReachEnd` for `check_faults`; a check that changes the server puts it back
through `cleaned_up`. An offer has no answer and nothing orders one
client's connections against each other or against another client's, so
`ReachEnd.offer` waits for a request sent behind it on the primary. The
`reach` event's counts move at most every 500 ms (rule 10): wait for the event
that says a thing, never for the next one.
**The connections** need `service.status`'s `reach` to be "available": a dev box
with `passt` holds them, and CI skips each with the service's words
(`need_routing`), as `COLLINS_PASTA=/nowhere python3 scripts/run_conformance.py`
does here. So a change to the launch, the forwarder or the relay's `tcp` half
wants a run by hand. The probe's `N` connects from its own process
(`fake_claude.Dialled`, `probe.Connection`), to the documentation networks of
RFC 5737 alone; `Reach.connect` waits for its `reach.open` and makes another when
one went out natively, an event being no word that the forwarder has the routes
yet. A connection no check made fails `check_faults`. A restart is two checks,
`ready: true` (skipped likewise) and `ready: false`, each of which has a program
connect afterwards; and CI holds that a spawn which asks for `ready: true` is
launched plainly. A connection that is refused or cut has to read as a reset
(`Reach.is_reset`) while the program has not ended its own direction, so a check
that asks for one must not half-close first; of one that has, the page allows an
end too, and `check_cut_while_reading` notes which (Collins: an end). One that
has read the client's end sees the cut only as it writes
(`check_cut_while_writing`): it writes until that fails, and the first may not. Not held: how soon an offer is in force (a note with the
count), an event's `parent` (the page gives no way to ask for a
session that another one starts; `check_reach_exec.py` has it), and rule 12, which binds the client.

**A program's output is a report, and reports can be lost.** The probe reports
over the pty, twice as long in hex, and a client 4 MiB behind is cut off and
redrawn (index.md, *Flow control*), which no report survives. So a program that
prints megabytes is asked for a `digest`: of both outputs, or of `"out"` or
`"err"` alone where the check reads the other.

**The data** (`conformance/data/`) and its gates: `queries.json` is the
page's three tables in the page's notation (`tests/test_conformance_data.py`
parses the page with `scripts/termcontract.py` and compares);
`decrqm-modes.json` and `vte-palette.json` are measurements of VTE 0.84
written by `scripts/check_conformance_data.py --write` (headless; the same
script without `--write` is the e2e check that re-measures them);
`screens/*.json` is every synthetic scenario's bytes with VTE's capture and
cursor, written by `scripts/check_termscreen_parity.py --write` from the
goldens (a `@` in a scenario's name is `__` in the file's);
`streams/` is the recorded fixtures copied by the same `--write`. A
scenario added to `tests/fixtures/streams/scenarios.py` needs that `--write`
run, or `tests/test_conformance_data.py` fails.

**Reading a fail against the service.** The `conformance` CI job runs the
kit against this checkout's service, so a fail there is the most valuable
thing the kit finds: report it with the bytes and a reproduction; never
soften the check to pass. The kit prints what it saw against what the page
says; the first question is which of the two is wrong. Four facts the
checks already get right and a reader may doubt: OSC 9;4 carries an empty
percent field (`9;4;3;`); the `Try "` hint is drawn with cursor movement
between its words; a transcript opens with metadata records that carry no
timestamp or cwd, and none exists before the first submit; a fall of `busy`
takes one of two roads (a quiet under a second ends nothing; a progress
clear ends the turn while output flows, and a rise may follow at once).
