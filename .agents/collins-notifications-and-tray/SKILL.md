---
name: collins-notifications-and-tray
description: >-
  How Collins tells the user something: the NotificationCenter and its delivery
  table (notifycenter.py), in-app cards (notifyoverlay.py), the header bell and
  history sheet (notifypanel.py), the notification sound (notifysound.py),
  desktop notifications, the bell flash (flash.py), the StatusNotifierItem
  status icon and dock badge (statusicon.py, traymodel.py), the unread badge's
  meaning, close-to-hide, the daily update check (updatecheck.py) and Caffeine
  Mode (caffeine.py). Use when adding a notification kind or delivery,
  changing what the badge counts, debugging a stuck dock badge, touching the
  tray menu, or changing how a finished run or a bell is announced.
---

# Notifications, the status icon, updates and Caffeine

## Who owns what (PR-1.11)

The service produces every record and owns the history and the unread set
(split spec §3.13): `service/notifications.py`'s `ServiceNotifications`
holds a `NotificationCenter` over state.json's records (persisted after
each change; `notifications` is no longer a key a client writes) and
publishes `notify` events (the snapshot oldest first, then each row that
appeared, changed or left, `removed`). `app.notification_center` is the
mirror, `remotenotify.RemoteNotifications`: the center's API, every write a
request — `post` (`notify.post`: the service mints the id and time,
coalesces a bell, replaces an update), `remove`, `clear`, `set_green`
(`notify.green`; a counted finish is decided by the service's tracker,
which sends the `finished:<session>` notify event), `rekey_session`, and the reads (`seen`, told
to every other client), applied here first. Listeners hear one `changed`
per write. On a reconnect `reset()` empties the rows but announces
nothing until `App` calls `resynced()` after the subscribe
snapshot has landed (the first connect's too: it is also what makes the
mirror live, below): announcing the emptied rows made the app withdraw
every standing desktop notification (its "no unread row left" rule),
which the snapshot never re-sent; held, the one `changed` sees the whole
history and only a row read elsewhere meanwhile comes down. A row the
service posted with no client (a `notify_user` from a detached session)
arrives in that snapshot unread and is never announced on the desktop:
the snapshot never delivers (the `notify_command` sink, below, is what
runs for it). **The one exception is the service's own words**
(`notifycenter.SERVICE_WORDS`: kinds `web`, mobile-web D44, and `interrupted`):
`resynced()`
tells `on_posted` of each unread one the snapshot brought that this process
has not told yet (`_told_own`, in memory). A launch's snapshot lands before its
window exists, so `App._owed_posted` holds those until 1 s after the first
`present`. Each client
applies the delivery table below with its own
focus; the card, sound, desktop notification, flash, tray, dock badge and
Caffeine are pure client. **A row's text is a msgid and args** (§3.14):
`Notification.msgid` / `args` cross the wire and are persisted beside an
English `body` (for an older build); a client shows `i18n.translate(msgid,
args)` (no args: never formatted — an agent's `notify_user` text is its own
msgid). Collins' own words are `BELL_MSGID`, `FINISHED_MSGID` and the
update's body. A record from before has its body read as its msgid.
`notify_user` from a session with no tab on any client is recorded unread
with its session flagged (`service/tools.py`), whether or not a window is
open on another session, and goes to the command sink when none is.

**A session with no tab** (one-session-tab spec §3.3) reaches the person
through three roads, each ending in `MainWindow._deliver(None, …,
notification=row)` with a focus that is never `selected`:

- *Rows the service posts.* `RemoteNotifications.on_posted` hears a row that
  is new to the mirror, unread, a message or a bell, and names a session;
  and a bell row again each time its `count` rises (a bell rings each time,
  as a tab's does). Never a row of a snapshot (`_live`, False from `reset()`
  to `resynced()`), one that changed in any other way, one under a client's
  own name for a tab (`is_client_local`: a draft, `placeholder-N`), or this
  client's own post. Its own is told by counting echoes (`_own`: the sync
  channel's reply names the row before the main loop lands its event, and
  each event uses one up) or by `_posting`, for a link that delivers inside
  the call. `App._on_row_posted` gives it to the main window's `announce_posted`
  only when **no window has a tab** for the session: a tab announced its own.
- *Finished runs.* With no tab in any window the main window takes the
  finish (`run_finished_unshown` marks the greens owed) and the green row's
  announcement (`announce_finished_unshown`), under the same gates.
- *Bells.* A `termstream.Bell` on an agent pty with no attachment is posted
  by the service (`ServiceCore._on_bell`), in a window's own words
  (`BELL_MSGID`), so the center coalesces the two; no unread flag, no command
  sink. A row is a write to state.json, so one post per main-loop turn and
  then at most one per pty per `BELL_FLOOR_S` (5 s): a BEL inside the floor
  only marks `_bell_floor[pty]` owed, and `_bell_floor_over` posts one for
  however many rang (or drops it when a client attached or the pty went).
  The timer is `ServiceCore._timeout_add`, which the tests replace. An
  attached pty posts nothing: its client's VTE rings. It is a row even with
  *Bells from other sessions* off (that setting is the device's: it decides
  the card and the sound).

**The id such a row is filed under** is its sidebar row's
(`ServiceCore._row_id`, for the bell and for `notify_user`): the forked
conversation's for a fork that wears its origin's id and has found its own (a
sandboxed one, with a CLI that has no `--session-id`), a
resolved session's own, else `pty:<id>`, never a fork's origin. A `pty:` row
sets no unread flag; opening its pty reads it (`_open_placeholder`). Once the
session has an id (`session_resolved`, `session_forked`) `_refile_rows` moves
its rows there through `center.rekey_session`, so opening the session reads
them, and flags the session for an unread message. A client hears each as an
event for a row it has: moved in the mirror, not news. The desktop
notification up under `pty:<id>` is withdrawn and not sent again.

**A click goes through `App.focus_session_id`**, whatever was clicked (a
card, a history row, a desktop notification, the status icon): the tab is
raised, or with none `notifycenter.click_target` decides. A session the store
knows is opened as its sidebar row is (attached when it runs, resumed when it
ended), a `pty:` or draft id takes the window's placeholder road, an archived
or unknown one presents the window and opens nothing, and a click with no
service to ask waits for the next connect (`_focus_owed`).

**Several clients**: every connected client announces a session it has no tab
for, by its own focus, also while another client shows it. Nothing the
service knows says that somebody is looking, and a missed permission bell is
worse than a second ring. A bell is the exception: the service posts one only
while **no** client is attached to the session, and an attached client posts
its own only with its *Bells from other sessions* on (or nothing, for its
selected tab), so where that client has it off no other window hears the bell.

`scripts/check_tabless_notifications.py` holds all of it. Its stub submits a
prompt first: a fresh spawn's progress hint is no turn until one was.

**The command sink** (`notify_command`, PR-3.4, spec §3.13/§3.24). A
`SERVICE_SETTINGS` string, default `""`: an argv template.
`ServiceNotifications.sink(kind, session, title, project, body)` runs it
when the setting is non-empty and `has_clients()` is false (the core
passes `lambda: bool(self._subscribers)`; a bare instance uses its own
subscribers), or, with `always=True`, whoever is. Four producers call it: `SessionTools._headless_notify_user`
(kind `message`, the agent's text as the body), `ServiceCore._web_notify`
(kind `web`, at once; session, project and URL empty, the phone's own name in
the body), `ServiceCore._interrupted_notify` (kind `interrupted`, the same way;
the one user of `always`, for the sessions the loop guard left stopped or did not
tell to go on) and
`ServiceCore._push_finished` when `_subscribers` is empty (kind
`finished`, body `Finished a run`, the item's name and project). A message
goes at once; a counted finish is **held** (`service/finishpush.py`,
`FinishPush`, GLib-free, timers injected; `ServiceActivity.push`).
`_land_finish` owes the session a push under exactly the conditions it
announces, and a timer sends it once the session has stood not working for
one whole `notify_finish_delay` (a service setting, 10 s, clamped 0-600 in
`ServiceCore._finish_push_delay`, read at every arm). "Working" is
`ServiceActivity._working`: a tracker key of the session busy, or a
background descendant read at that moment (the /proc poll lags 2 s; a
/bg is not looked at, `_land_finish` owes nothing under one). A background
agent (the `Agent` tool async, one a `SendMessage` woke) has no process of
its own, but it is a busy key: the CLI keeps its progress hint busy, and
repaints the agent's row every second, until the last agent has reported and
the turn after it has ended (measured 2026-12-22 on CLI 2.1.352 through
2.1.355), so the hold reads no transcript for one. Should a push ever go out
under a running agent, re-measure that first. The keys and
the session are `_held_as`'s: every id of the forward chain, and the live
session found through the chain (`_attached_session`) with its id and
handle, so a conversation running on under a later id is still read. A
working session is looked at again every `max(delay, RECHECK_S)` with no
limit, so a dev server left under the agent holds the push as it holds a
window's pole. The looks only sample, so the tracker's rising edge is told
to the hold too (`_on_change` → `_touch_owed` → `FinishPush.touched`): a
key of an owed session going busy between two looks counts as work seen,
and the next quiet look starts one more delay (a turn that starts and
ends inside the delay with no counted finish, an interim wake-up, would
otherwise slip through). `touched` moves no timer, so a look is always
armed and the push is late, never lost; every rise counts, an idle
repaint's too. A second finish restarts the wait and
still sends once; a `subscribe` drops everything owed, and nothing is sent
late after it; what is owed is in memory only. The hold is the service's
own "not working", not the green edge a window announces on: with no
client nobody can clear `unread`, so an edge rule would send one command
per session until a window looked, and the later finish that carries the
real result would be silent (the review of PR 687). `activity_call
("push.owed")` is the probe's look at it; INFO logs `finish push: <id>
owed / held (why) / sent / dropped for a client`. The
run (`run_command`) is `shlex.split` and a `Popen` argv, **never a
shell and never expanded** (the values are in the environment only:
`COLLINS_NOTIFY_KIND/_TITLE/_BODY/_SESSION/_PROJECT/_URL`, bounded and
NUL-free by `command_env`; the URL is `remotelink.session_url` of the
transcript the producer passes, read on the run's thread, empty with no
`bridge-session` record; the record outlives Remote Control being turned
off, so a link can be to a page nobody serves) on top of the service's spawn environment
(`ServiceNotifications(environment=core._spawn_env)`: the login-shell
overlay less `SPAWN_ENV_STRIPPED`, never `os.environ`), `stdin=DEVNULL`,
stdout and stderr to /dev/null, waited on the program (`proc.wait`, never a
pipe: a backgrounded or daemonized child neither reads as a timeout nor holds
the thread), its own session so a
timeout (10 s, `COMMAND_TIMEOUT_S`) kills the group. It runs on a
daemon thread (`run_async`), never the loop, and fails soft: an empty
or unsplittable template, a missing program, a timeout, a non-zero
exit are logged and skipped. `notify.test {command}` (the Preferences *Send test* button, D62) runs the
**text it carries** (the box's, not the saved setting, so a refused save
cannot test the old command) regardless of clients, on a worker thread: an
empty or unsplittable command is `invalid`, a run replies `{status}`, one
that won't start or times out replies `{error}` (one line, at most ARG_TEXT_MAX), never
both. Its variables are the test values (`KIND=test`, TITLE "Collins test
notification", BODY "Sent from Preferences", SESSION, PROJECT and URL empty). A test injects `get_setting`, `has_clients`,
`run_async`, `run`, `dispatch` and `environment` into the constructor.

The row is the Notifications group's Service half (the group is `mixed`,
`prefs._build_notify_command_rows`): an `Adw.EntryRow` "Notification
command" saved by the parent-branch entry's helpers (`_save_git_word` and
friends, validator `remotenotify.command_ok`: `shlex.split` does not raise),
a *Send test* suffix button and a caption row. *Send test* commits the box,
then `remotenotify.run_test(text, on_result)` sends `notify.test {command}`
with `link.send`; the caption shows `Exit status N` or the service's `error`
(error style for non-zero or an error) until the box changes. Under them the
*Finished-run delay* spin row is `notify_finish_delay`.
`scripts/check_notify_command.py` drives it against a real service.

## The center (`notifycenter.py`, GTK-free)

`NotificationCenter` owns every notification Collins has raised, the number
every badge shows, and the **delivery table**; the widgets hang off one
`changed()` callback (`connect` / `disconnect`). Kinds: `message`
(`notify_user`), `bell` (a terminal BEL), `finished` (a run ended and nobody
looked — a *synthetic* row `set_green` owns, tracking the sidebar's unread
flag one-for-one), `update` (a newer Collins; no session), `web` (the web
interface paired a phone or paused pairing; no session, posted by the service
alone, delivered as a message is; its title is a msgid too, which the mirror
translates), `interrupted` (what became of the sessions a crash or a reboot took,
posted by the resumer once it is through, a row for each outcome and none for a
session the person dealt with: `running`, archived or gone by then; and once its
messages are settled, who was asked to go on and who was not, `running` ones named; treated as `web` at every site, through `SERVICE_WORDS`). A *message* with no session is a tab's with no
id yet and `RemoteNotifications._is_news` never announces it, which is why these
have kinds. Their desktop notifications are sent under the row's id and
withdrawn when the row is read (`App._unread_words`). Focus states from
`focus_state(any_window_active, tab_window_active, tab_selected)`:
`selected`, `elsewhere` (in Collins, another tab), `unfocused` (no Collins
window active — hidden windows are never active).

**What a finish is.** The tracker's busy→idle edge is the service's since
PR-1.12a (`service/tracking.py` `ServiceActivity`, D29; before it the
window's `_on_session_finished`) and is not trusted on its own: the CLI
repaints part of its idle screen ~3 s after a turn and then every 30–55 s,
the echo gate reads an unprompted repaint as output, and each one landed a
redraw-inferred finish with the transcript unchanged (measured 2026-09-07).
So the edge is judged first against the session's transcript
(`service/finish.py` `FinishJudge`, `tests/test_finish.py`):
`TranscriptModel.stamp` is `(turns_ended, replies)` — main-chain
`system/turn_duration` records (the CLI writes one at the end of every
completed turn, ~20 ms before the progress hint clears; an interrupted turn
writes none but its partial `assistant` lines count) — and
`activity.FinishLedger` on the session (`session.finish_ledger`, armed by
the first transcript read that lands) says `FINISH` when the stamp moved
since the last counted finish, `FINISH_DUPLICATE` when not. Compared, never
counted: a Workflow turn is two transcript turns under one hint and owes one
notification. A duplicate is **held** for `activity.FINISH_CONFIRM_S` (4 s)
while the session re-reads the file (`FinishJudge.hold`; the read landing on
the service confirms it early (`transcript_landed`), a new busy edge drops
it, the window running out drops it with `finish ignored (transcript
unchanged)` in the debug log). The final verdict also takes the file's size
as a second witness: growth the parser didn't understand still counts, so a
CLI that stops writing the record can't silence a session. A finish the
ledger counts is still not landed when `TranscriptModel.latest_turn_interim`
says the latest turn is a background task's interim wake-up
(`FinishJudge._deliver`): its opening user line has `origin.kind:
"task-notification"` (or `turnOrigin: "task_notification"`) and either
`resultEndsInWaitingNote: true` or the note "background work of its own
still running" before the `<result>` (an older CLI writes the note alone;
measured 2026-12-04). The mark is the opener's, so an edge judged before the
turn end is read is judged the same; a notification inside an open turn
never sets it (a turn the person interrupted closes on the CLI's
`[Request interrupted by user` line). The ledger's baseline has moved past
it, so the repaints after it stay duplicates. Unarmed sessions
(fresh spawn before the resolver binds, an attach whose file is still
loading, transcript saving off) pass every edge, logged once at INFO; a
session with no row yet hears its edge as a `finished` field of its
`session` event, by handle, and the tab flags its placeholder. Only a
counted finish (or `_flag_unread`) *announces*: the service flags the rows
unread (`store.set_unread`) and sends every subscriber a `notify` event of
kind `finished` (id `finished:<session>`, never persisted), which
`RemoteNotifications.on_finished` hands to the app: the window holding the
tab re-reads its pull requests and marks the green as owed its announcement
(`MainWindow.run_finished`), and `_announce_finished` stays silent for a
green that merely came back because a busy blip ended.
`scripts/check_pr_refresh_on_finish.py` drives all of it through the
`debug.*` probes (its counting edges append a `turn_duration` line first;
one edge fires with the file untouched); `check_notifications.py`'s tab has
no transcript path, so its ledger never arms and its static-transcript
finishes pass.

`delivery(kind, focus, announce_finished_runs)` returns a frozenset of
`card`, `sound` (beside a card or a desktop notification — GNOME never sounds a Gio.Notification, it has no sound hint to carry),
`row`, `row-read`, `flag` (sidebar unread), `flash`, `desktop`, `beep`.
Rules it settles: a message to the selected tab is a read row and nothing
more (nothing silently does nothing — `tool_reply` tells the agent where it
went); a bell from an unfocused Collins is a desktop notification, from the
selected tab the compositor beep and no row; `finished` is a row only unless
*Announce finished runs*, then it goes out exactly as a message would (riding
the synthetic row's own edge: `App._sync_green` → `MainWindow.announce_
finished`; `_on_session_finished` announces nothing itself); an update is
card+sound or desktop, plus a row. Unknown kinds/focuses **raise**.
`without_cards` (the `inapp_notifications` switch off) turns card+sound into
desktop. `MainWindow._deliver` executes a set; `notify_session` is the entry
for `notify_user`.

**The badge counts unread notifications**: every unlooked-at finished run
(the synthetic green row: appears when a session's unread flag comes on,
*leaves* — is not marked read — when it goes off) plus every message and
bell nobody has gone to. Never unread + working: a busy row's green row
counts 0 until the turn ends (`SessionStore.busy-changed`). Placeholders
(tabs without a session id yet) are keyed by placeholder id and rekeyed on
resolve (`rekey_session`); their green rows are driven from `MainWindow._set_
placeholder_unread` since store rows only. Message, bell, update and web rows
persist in `state.json` (`clean_records`); finished rows don't. Reading:
going to the session marks its rows read (`mark_session_read`); opening or
scrolling the sheet reads nothing.

Sounds: `notification_sound` is `default` (the desktop theme's
`message-new-instant`, walked at play time), `none`, `theme:<event>`,
`bundled:<name>` (five CC0 files under `data/sounds`, package data via the
`collins/sounds` symlink — adding one means the file, a `SOUND_BUNDLED` row,
THIRD_PARTY_LICENSES.md, `debian/copyright`, the RPM License and the PKGBUILD
license array; `verify_wheel_data.py` globs the dir), or an absolute path.
`sound_file` resolves it; `notifysound.play()` is a reused GStreamer `playbin`
behind a soft import (falls back to `Gdk.Display.beep`), debounced and
single-flight, honouring `org.gnome.desktop.sound`'s event-sounds switch.
`Gtk.MediaFile` was rejected (needs a media backend a fresh desktop lacks).

## The widgets

- `notifyoverlay.NotificationCards`: a box in the window's full-window overlay
  (`MainWindow.lightbox_overlay`), each card a `Gtk.Revealer` revealed on the
  next main-loop turn so it slides; a 32 px tile with the project's icon,
  title, kind mark, age, two body lines, project footer, a × that dismisses
  the card **only** (the row stays unread — the badge means "waiting for
  you"). Escape never touches a card. `notification_color_scheme` pins the
  card light/dark by re-pinning `--card-bg-color` / `--card-fg-color` /
  `--card-shade-color` under a class (`card_scheme_class`); the dark bg is
  flattened to `#333337` because Adwaita's is translucent.
- `notifypanel.NotificationBell` (header toggle wearing the count as a pill,
  `traymodel.badge_text` caps at `9+`) and `NotificationSheet` (an
  `Adw.OverlaySplitView` wrapping the content stack, collapsed, sheet as the
  end sidebar — scrim, slide and Escape for free; `active` ↔ `show-sidebar`
  bound both ways). Ctrl+Shift+B.
- Desktop notifications go out under the session id (replacing) and are
  withdrawn on archive and when the unread flag comes off; the one-time
  "Collins is still running" notice (`collins-hidden`) is withdrawn by
  `App._dismiss_hide_notice` on every way back.
- `flash.py` pulses `.bell-flash` (the app's only "look here" animation) on
  the header bar, tab and row; its inset box-shadow uses a 9999 px spread
  because GSK fills inset spreads center-out, and capsules animate
  `background-color` instead.

## The status icon (`traymodel.py` + `statusicon.py`)

GTK4 has no `GtkStatusIcon` and libayatana is GTK3-only, so `StatusIcon` puts
a StatusNotifierItem on D-Bus by hand (`org.kde.StatusNotifierItem` at
`/StatusNotifierItem`, `com.canonical.dbusmenu` at `/MenuBar`) via
`Gio.DBusConnection`. `traymodel` (GTK-free) decides everything: `status_for`
(`Passive` / `Active` / `NeedsAttention`), `badge_text`, `artwork_for` (the
glass: barber pole while `working > 0`, the drink while unread, empty
otherwise — `<app id>-panel*.svg`, three drawings, **no animation**: SNI has
no frame API and every `NewIcon` is a round trip), `tooltip_for`,
`menu_entries` (jump to a session, show windows, quit; under the first row one
insensitive line, `MenuEntry.enabled` False, says how many sessions have client
access while any does), and
`tokened_action` (spend the host's activation token via
`Gtk.Window.set_startup_id` right before `present()` — `App._present` — or
mutter shows a busy cursor for 15 s). Every action spends it, Quit
included (`App.quit_all_windows`): mutter completes the sequence only on a
**mapped** window, keeps a token sent for an unmapped one pending until it
maps and drops it uncompleted if the window goes first, so Quit presents
the front on-screen window with the token before the close, and with every
window hidden shows the front one and closes after its first frame
(`App._after_first_frame`, a second at most). Facts about GNOME's
`ubuntu-appindicators` host: property changes travel only as `New*` signals
(`PropertiesChanged` is ignored); a `Passive` item defers refreshes; the
DBusMenu client **merges** property dicts by id and resets nothing, so every
row states its whole set (`type`, `label` and `enabled`) every time; click routing keys
on introspection finding `Activate` (left single = menu, double = Activate,
middle = SecondaryActivate); the badge is composited into `IconPixmap`
(digits centred on **ink**, half-pixel origin) because `IconName` resolves in
the host's process. Ubuntu Dock's `com.canonical.Unity.LauncherEntry` gets
the same count. Throwaway app ids never register an item; `App.tray_host_
present` caches `watch_availability` so the close path never blocks.

Close-to-hide: `quit_with_running_sessions = "hide"` (or the dialog's Keep
Running) hides the window, sessions keep running with no
`Gio.Application.hold()`, the icon/a notification/a relaunch presents it
again (`App._present_main_window`); every dialog presents through
`dialogs._present`, which unhides an invisible parent first.

**Which sessions it lists** (`App.tray_view`): each window's
`tray_sessions` answers for its own tabs, and the main window
(`App._main_window`) adds what runs with no tab in any window
(`traymodel.tabless_sessions`, GTK-free, the window passing its reads), so
several windows never list one session twice: the store's `running` rows, and
one `pty:<n>` "New session" row per `store.unresolved_ptys()` entry (an unsent
thread, a fork before its first prompt; an unsandboxed fork for its whole life
with a CLI that has no `--session-id`), as the sidebar has. An
archived session that still runs is in neither the list nor Caffeine's count,
with a tab or without, *Show archived sessions* on or off: with it off the
client has no row to count, and a click on one would open nothing.
`RemoteStore.row_out_of_sight` is the one predicate, passed to
`tabless_sessions` and `any_working` and asked of the tabs in `tray_sessions`
and `has_working_session`; not in `_busy_sessions`, which the header's pole
reads beside every listed row's `busy`. "No tab" is asked
by the id and by the pty (`_session_shown_on_device`): with such a CLI a
sandboxed fork's tab is bound to no conversation's id while its row reads
`running`. A tab with no
id yet is a count (`tray_placeholders`), never a row. The repaints come from
the store's own signals (`busy-changed`, `running-changed`, `refreshed`, which
a rename ends in) and the center's, not from tabs alone: a row with no tab has
no tab to speak for it. `running-changed` also fires, with an empty id, for a
pty that has no session id. `scripts/check_tabless_presence.py` holds this and
Caffeine's half.

The tray menu's Quit is `App.quit_all_windows(detach=True)` →
`MainWindow.request_quit(detach=True)`: it skips the running-sessions
dialog and detaches every session whatever `quit_with_running_sessions`
says (the sessions run on in the service). It still asks Save Changes? for
unsaved editor buffers, and still shows the running-sessions dialog when a
command runs in a terminal panel whose shells the quit would end
(`_panel_ends`: a session whose CLI has exited, a service that keeps none).
`app.quit` (the app menu, Ctrl+Q) and the window's close follow the setting.

**A stuck dock badge** has two sources: ours, and Ubuntu Dock's own counter
of undismissed notifications in GNOME's message list. Read the live item's
`ToolTip` over `gdbus` — if it says unread 0, the number is the dock's; clear
with `org.gtk.Notifications.RemoveNotification <app id> <key>`.

## Update check (`updatecheck.py`)

Once a day (`due()`: a day since an answer, an hour since a failure) GET
`/repos/episode6/collins/releases/latest` through `gh` when installed and
signed in (5000/h), else anonymously with `If-None-Match` (a 304 is free).
Cache `~/.cache/collins/update-check.json` (`checked_at`, `failed_at`,
`latest`, `url`, `etag`, `notified`) — never `state.json`. A newer version is
one `KIND_UPDATE` row (`update:<version>`, announced once ever); `retire`
drops rows the running version caught up with. `harnessed()` refuses under
`COLLINS_USAGE_FIXTURE` or a non-release/debug app id so e2e card counts stay
deterministic. Compare is PEP 440-lite (`0.1.2.dev0 < 0.1.2`).

## Archived sessions still running

`KIND_ARCHIVED_RUNNING` is one row, posted by the service
(`ServiceCore.note_archived_running`, once per install; a second one for
background agents when their list is read late) with no session of its own: the ones an older version archived and left running. It is news to every
window (`remotenotify._is_news`), its click and its desktop action open
`win.stop-archived-running`'s dialog, which reads who runs **then**, and the row
goes when there is none.

## Caffeine (`caffeine.py`, `App` inhibitor)

The header's cup: `Gtk.Application.inhibit` with SUSPEND (+ IDLE when
`caffeine_keep_screen_on`, off by default), armed at launch by default
(`caffeine_on_launch`, on the `caffeine_launch_timer` = Until idle), by timer (`caffeine.py` owns the durations and the
button wording so menu, setting and countdown can't drift), indefinitely, or
**until idle** — `App._follow_activity` keeps the inhibit while any session is
working and releases `caffeine_idle_grace_minutes` after the last stops,
re-arming when work resumes. `App._sessions_working` is polled once a second:
any store row that counts (`caffeine.any_working`), tab or no tab, or a
window's `has_working_session` (a placeholder tab, which has no row). The rows
are asked over a remote connection too (never gate them on `App.local`: a
window shows one session, so a click in the sidebar would start the grace
while others work). While the connection is
not `connected` neither is asked (`caffeine.link_counts`): `busy` is then the
last word before the loss, and the grace starts instead. A row
counts when it is `busy`, not archived, and `running` or not `background`: a
fork that wears its origin's id (a CLI with no `--session-id`) is tracked under
it, so its work marks the origin's row, which nothing runs. A /bg agent with no pty of the service's holds nothing; one
a session is attached to is that session's row, `running`, and counts. A check that arms Caffeine replaces `App.inhibit` / `App.uninhibit`
first, and seeds `caffeine_on_launch` off.

## Footguns

- Every notification should go through the delivery table so it reaches the
  desktop when the app isn't focused — no bespoke banner paths.
- A never-selected tab's VTE emits `bell` but rings nothing; the app's own
  sound removes that accidental silence deliberately.
- `Adw.ComboRow` values are ~130 px: "Follow app" fits, a subtitle that wraps
  squeezes it to "Follo…".
- `GLib.idle_add` landings in the usage panel and notification flows must be
  `PRIORITY_DEFAULT` (CI Xvfb starvation).
- CI's image has no GStreamer, so what `check_notifications.py` asserts
  behind `if notifysound.available():` (the Sound row's choices) never runs
  there: run the check on a machine that has it after touching the picker.
- Tray e2e needs an in-process `StatusIcon` fed `_item_call` directly
  (`check_status_icon.py`, which grows the session list mid-check to catch the
  merge-by-id trap).

Related: `collins-session-mcp-tools` (`notify_user`),
`collins-sessions-and-sidebar` (unread/busy flags), `collins-gtk-sharp-edges`.
