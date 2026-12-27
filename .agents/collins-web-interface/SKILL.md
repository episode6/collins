---
name: collins-web-interface
description: >-
  How the web interface works in Collins: the HTTPS listener inside
  collins-service that serves a phone's browser on a private network
  (service/web.py, WebFront). Covers the settings and the listener's life, the
  certificate it makes with openssl (webcert.py), the source gate before TLS and
  the "machine itself" rule, the host, cookie, CSRF, pairing-code and rate rules
  (webauth.py), the body and connection bounds, the pages and their one script
  (webpages.py), starting, resuming and adding a project (service/weblaunch.py), pairing a phone (web.pair, collins-service --web-pair, the QR
  code, devices.json, the notification), revoking one (web.revoke, --web-devices, --web-unpair), renewing the certificate (web.renew-cert), the projects and sessions it lists
  (service/weblists.py) with the claude.ai link and the Remote Control banner
  (remotelink.py), web.status and its words (webstatus.py), the Preferences
  group (websettings.py).
  Use when changing any of those modules, adding a route, a page or a header,
  adding a problem or a web.* request, building a later PR of
  ~/specs/collins/mobile-web.md on top, or debugging "Not listening", "Refusing
  everybody", a phone that is closed before any page, a certificate a phone
  trusted and no longer does, a 421, a form that is a 403, a phone sent back
  to /pair, a project or session that is a 404, a phone's list that is not the
  sidebar's, or a prompt from the phone that was not typed.
---

# The web interface

`~/specs/collins/mobile-web.md` is the design. Built so far: the listener, its
gate and the certificate's pages (PR-W2), pairing (PR-W2b), the projects and
sessions (PR-W3), starting and resuming them (PR-W4), drafts saved as you type
(PR-W4b), and the status, QR code, paired phones and renewal in Preferences with
revoking from the command line (PR-W5). A running session is not prompted from the
web: its page opens it in the Claude app. What was left out is the spec's §7.

It is the only thing of Collins' that listens on a network, and it runs **on the
main loop of the process that owns every session's pty**. Nothing in it may
block, raise out of a callback, or leave a descriptor behind.

## Who owns what

| Module | What |
| --- | --- |
| `service/web.py` | `WebFront`: the settings, the accept loop, both handlers, the routes, `status()`. The one module here with Gio and Soup |
| `service/weblists.py` | What the lists hold, as plain dicts, from the store and `StoreFeed.item_fields` |
| `service/weblaunch.py` | `Launcher`: the New session form and its check, the launches and what their page says, a resume's spawn request, `own_trees` and `project_path` |
| `service/webdrafts.py` | New-session drafts: `decide` (where a save's text goes), `before_client_write` (what a window's write keeps), both pure, and `Desk`, which applies them to `AppState`, with the page memory and the limits |
| `remotelink.py` | The claude.ai link of a transcript (`url_for`, `LinkCache`), and what the CLI's settings say of turning Remote Control on by itself (`on_at_startup`: `RC_ON`, `RC_OFF_MANAGED`, `RC_OFF`, `RC_UNSET`) |
| `webauth.py` | The rules, pure: `bind_allowed`, `parse_sources`, `source_allowed`, `address_is_own`, `host_allowed`, `SourceBuckets`; and for pairing, `DeviceBook`, `DeviceFile`, `PairingCodes`, cookies, CSRF |
| `webcert.py` | The certificate and the authority a phone trusts: `ensure` (blocks: openssl), `web_dir`, `der_from_pem`, `fingerprint`, `mobileconfig` |
| `webpages.py` | The pages: strings in, HTML out. No Soup, no service object. `NEW_SESSION_JS` is the one script |
| `webstatus.py` | `web.status` in words, for Preferences and `--check`, `--web-pair`, `--web-devices` |
| `websettings.py` | Preferences' rows under the settings: `WebRows` (the status, the phones, the renewal) and `PairDialog`. The one client module, and GTK |
| `qrrender.py` | A string as a QR code's rows (over the vendored `qrcodegen.py`), and those as terminal text |
| `service/main.py` | `web_asked`, which the three share, `web_pair` with `pairing_lines`, `web_devices`, `web_unpair` |

`ServiceCore.web` is a `WebFront` (None on a core with no state, whose hello then
lists no `web`). `Service` calls `start_web` after the API socket listens and
`stop_web` first thing in a stop. `_req_state_set` calls `apply_settings` when one
of `web.SETTINGS` changed; a failure there never fails the write.

## The listener's life

`apply_settings` → `_ensure` (a worker) → `_obtained` (the main loop,
`PRIORITY_DEFAULT`) → `_listen`.

- **One certificate at a time.** What is asked while one is made is seen when it
  lands: `_obtained` compares what it was asked for with the settings now, and
  makes another rather than serve a stale one. After `stop` or a switch-off it
  lands on nothing.
- A changed allow list never touches the listener or its connections; another
  address or port closes it and every connection first.
- **On `*` or `0.0.0.0`** `settings.bind` is `is_unspecified`: the certificate is for
  all of `webauth.machine_addresses`, `Host` must be the address the connection came
  in on (or a name), and the address shown is the default route's (`reached_at`). An
  address that comes later makes no new certificate once a phone is paired, or a
  laptop's phones would trust one per network: `problem` is `cert-address` until
  *Renew certificate*. With nobody paired `_look_at_address` renews it, each minute.
- A bind that fails (`listen`) is tried again every 60 s, a certificate that
  fails (`openssl`, `cert`) once a day or on the next settings change, which
  the `openssl` sentence tells the user to make.
- **A renewal is the same road with `renew`** (`renew_certificate`, answered at
  once): the swap is `_certificate`, which every later accept wraps with, so the
  listener and its connections stay. One asked for while another certificate is made
  waits for it; twice is once; a switch-off forgets it. One that fails is
  `_not_renewed` and never `_failure`: the old certificate is served on, and the
  problem is `openssl` or `cert` **with `listening` true**, for which `webstatus` has
  other sentences (`NOT_RENEWED`). The next renewal or settings change clears it.
  With no certificate yet a renewal clears `_failure` instead: `web.status` is then
  what it is at a start (enabled, not listening, no problem), which is how a window
  knows that one is being made. A renewal that waits (`_renew`) is dropped with the
  address or the names it was for.
- `status()["problem"]` is one of `protocol.WEB_PROBLEMS`. A new one needs its
  sentence in `webstatus.PROBLEMS` (a test holds the two together) and
  `docs/api/`.

## What a phone trusts

Measured on the user's Android phone on 2026-12-27, with certificates made for it:

- **Android installs only a `CA:TRUE` certificate** as one to trust. A `CA:FALSE`
  one gets "a private key is required to install a certificate".
- **Chrome there ignores an installed authority's name constraints**: a certificate
  for another address, signed by an authority fenced to ours, loaded with no warning.
  So the fence protects nobody on Android, and what does is that **the authority's
  key is kept nowhere** (`webcert._sign`): it goes from the first openssl's stdout to
  the second's stdin. Never write it, log it, or put it in a `Result`. The
  constraints stay for whoever enforces them (OpenSSL does).
- **Chrome goes on marking a host "not secure"** once its warning was passed, on
  every port of it and with a certificate it trusts by then. An incognito tab tells
  the two apart.
- The fingerprint shown everywhere, `cert_sha256`, `/collins.crt` and the profile
  are the authority's (`ca.pem`). `cert.pem` is served alone, without it.
- An authority with no DNS name in its constraints may sign for every DNS name, so
  one with no `web_names` is fenced to `collins.invalid`. The leaf's CN has spaces:
  openssl holds a CN that could be a hostname to the constraints too.

## Collins accepts, libsoup serves

The `Soup.Server` never listens. `Gio.SocketService` accepts, `_admit` decides, and
only then is the connection wrapped in TLS and given to `accept_iostream`.
Measured on libsoup 3.6.6 and glib-networking:

- **One response per connection.** Such a server closes after the first, whatever
  the client asks. Nothing may come to depend on keep-alive, and a long poll costs
  a handshake each time.
- **An early handler's status does not stop libsoup reading the body**, into
  memory. So `_on_started` calls `_bound_body` first, for *every* request, which
  starts with `set_accumulate(False)`, and closes the connection of one it cannot
  put under the rules; `_on_early` turns it on for an accepted POST
  alone, whose body libsoup then keeps whole (measured), and past
  `BODY_MAX` (512 KiB: the longest prompt in a 4-byte script, percent-encoded) the
  connection is closed with no answer. A request whose
  connection is not in `_connections` cannot be bounded, and gets a 500.
- **`conn.is_closed()` turns true** on the accepted `Gio.SocketConnection` when
  the TLS stream over it ends, however it ends. That is how a place among the 32
  comes free: there is no signal.
- **The socket's timeout ends an idle connection quietly**, but a client that
  drips a byte resets it. `CONNECTION_TOTAL_S` and the sweep (a timer that runs
  only while something is tracked) are for that one.
- **The TLS handshake runs on GLib's shared task pool** (10 threads, growing
  slowly). 31 stalled handshakes make the next one wait 2 s; the main loop does
  not notice. Gio's `*_async` file calls use the same pool: nothing the service
  waits for may go there without a thought for it.
- `Gio.SocketListener`'s backlog is 10 unless set before the address is added; a
  burst past it waits a second for a SYN to be sent again.
- libsoup answers a request it cannot parse by itself, with no handler asked.
  The headers are on that answer because they are set at `request-started` too.
- **PyGObject cannot hand a handler a path or a query that is not UTF-8**: it
  raises before the handler runs, and libsoup answers a bare 500. That is why the
  body is bounded at `request-started`. `raw_paths=True` (a constructor's
  property) keeps the path as it was sent, so only a query can still do it, and
  `%2F` in a project's name is not a slash: `_find` splits first and decodes after.

## The gate

Order: source and cap at accept (closed, nothing said) → in `_on_early`, source
again (`403`, no body) → `Host` (`421`, no body) → method (`405`) → length (`411`,
`413`) → rate (`429`) → `_on_request`. The source is asked twice on purpose: the
list may have changed since the accept. A refused source spends no token.

**The machine itself is never let in by a range**, whatever address of its own it
comes from (`address_is_own`: can this address be bound here?): that is what
keeps a sandboxed agent, which shares the host's network, out of the pages. Only
a `/32` or `/128` (or the bare address) admits one. A probe that raises counts as
"own". Where the kernel lets a program bind any address, everything is "own", and
`status()` says `nonlocal-bind`. A container on a bridge is another host.

`sandboxplan.protected_paths` names the web directory, so that no grant can hand
the key to a box, and no box is built that would see it. The directory is
therefore under the user's data directory for **every** app id (`webcert.web_dir`),
never beside the MCP config: a throwaway id's config is in the runtime directory
and, with none, in `/tmp`, which every box is given, and each sandboxed launch
would be refused. CI has no runtime directory; to see what it sees, unset
`XDG_RUNTIME_DIR` (with `WAYLAND_DISPLAY` made absolute) for a check. Nothing is
made there until the interface is switched on, so a throwaway id leaves nothing
behind; a test that does switch it on sets `COLLINS_WEB_DIR`.

## Pairing

`web.pair` → `WebFront.pair` mints a code; `GET /pair?code=` puts it in the form;
`POST /pair` spends it (`_pair`), writes the device, posts the notification and
answers a 303 to `/` with the cookie.

- **The two route tables are the gate.** `_public` (`/pair`, the certificate's
  three, the style sheet) is what an unpaired browser gets; anything else, known or
  not, is a 303 to `/pair`. A new route goes in `_paired`, and
  `test_every_route_asks_for_what_it_should` fails until a new public one is
  written down.
- **A paired browser never pairs twice**: `/pair` with a good cookie is a 303 to
  `/`, the code not read, spent or counted. A second row for one browser is one no
  phone can present, and it counts toward the 20 (`DEVICES_MAX`) like those of a
  changed port, whose cookies have another name.
- **`WebFront.revoke` puts out one device or `all`**, whether the interface is on or
  off, and nothing else does: switching it off unpairs nobody, and no row is ever
  dropped by itself (a port can be changed back). `devices.json` is read once and
  written back whole, so editing it under a running service does nothing. `all` is
  one write, made even with nobody listed.
- **A revoke outlives the service** (D64). One whose write failed is `failed` to the
  caller, out in memory and still on disk: `DeviceFile.unsaved`, which is *the file
  lists somebody who is out* and not *the file is old*, or a stamp that could not be
  written would unpair everybody at the next stop. Asked again for the same id
  (`DeviceFile.pending`), it is written again: `failed` again, or done, and only then
  "no such device". `_write_device` is the one road to
  the file from `DeviceBook` and holds the timer (60 s, there only while it is
  unsaved); any write that works ends it. `stop` tries once more and else unlinks
  `devices.json`. A service killed in between is the one gap, and so is a directory
  where the unlink fails too (a disk gone read-only): an ERROR in the log.
- **Who can ask**: every `web.*` request is any client's of `api.sock`, with no rule
  of its own. That is a program of the user's own uid outside a box, which could
  read the key and `devices.json` as well. No session tool, no reach channel and no
  `ServiceCore.ask` reaches them, and no box is given the socket. Keep it so.
- **The person is told wherever they are** (`ServiceCore._web_notify`): the row, and
  with no client subscribed the notify command; a window that connects later
  announces the unread row (`collins-notifications-and-tray`).
- **A POST is from a page of ours or it is a 403** (`_own_page`, in the early
  handler: no body kept, no code spent). `Origin` must be exactly `https://` and
  the `Host` header; `Sec-Fetch-Site`, when there is one, `same-origin`. Behind the
  cookie, `_own_form` also wants the device's `csrf` field. A new form has
  `_hidden("csrf", …)`, and a script's request sends the same field.
- **`Referrer-Policy` stays `same-origin`.** Under `no-referrer` Chrome and
  Firefox send `Origin: null` with our own form (measured, 159 and 161), and nobody
  could pair. The price is a Referer with `?code=` to ourselves: no log line has a
  Referer, a query string, a body, a code, a token or a cookie, and
  `check_web_listener.py` reads the service's DEBUG log for them.
- **A code is spent before the rest can fail** (`TooManyDevices`, a full disk): the
  page says to get a new one. The device count is not looked at first: a page that
  said "full" to a wrong code would tell a stranger something.
- **A device is cut off in memory first.** `DeviceBook.revoke`
  refuses the device even when the disk write fails, and the page says so then.
- **The device's name is a stranger's text**: `webauth` cleans it, `_h` escapes it,
  and the notification says the source before it.
- The cookie has the port in its name, since a browser does not tell ports apart.
- `--web-pair` prints the same whether or not a terminal reads it: `ansi_blocks`
  names both colours, since an inverted QR code is not read; `NO_COLOR` draws for a
  dark background and says so. It never asks the terminal anything.

## In Preferences

- `WebRows` asks for `web.status` between the group's `map` and `unmap` alone: every
  5 s, every second while it starts or a certificate is made, and at once after a
  `web_*` setting (`_save_web_setting`), a revoke or a renewal. The setting and the
  status go down the same socket in order, so no wait is needed between them. All of
  it is `send`: nothing on the GTK main thread waits.
- Each request asks `apilink.has` in its own function. A hello that lost or got the
  family reaches an open dialog by `MainWindow.apply_families` →
  `PreferencesDialog.apply_families`, which hides or shows the group.
- **Every row is plain text** (`use_markup=False`): a phone names itself, and the
  service may be another machine's. On a terminal the name is a `repr`.
- The QR code is black on white in either scheme, on whole pixels, its border from
  the rows. It is a `Gtk.DrawingArea` that draws in `do_snapshot`: a draw function is
  handed a cairo context, which PyGObject refuses without python3-gi-cairo, which
  the .deb does not ask for (the dev box has none, the CI image has it), and the code
  is then a blank square with an error on stderr. The ten minutes are counted here from the reply's arrival: the service's
  clock may be another machine's.
- `Adw.ExpanderRow.set_enable_expansion(True)` opens the row; close it again.

## The lists

- **The order has one source**: `weblists.groups` is what the `rows` event is made
  of (`store.row_items`, `resolved_project_order`) under the sidebar's own three
  steps, Favorites, Chats, projects. When the sidebar's grouping changes, this
  changes with it, and `check_web_sidebar.py` says so.
- **What runs comes first on a group's page** (`running`, on every page of the list;
  `sessions` are the others, thirty to a page). The form is then behind a button
  (`webpages.new_path`, `?new=1`); a `?draft=` and a form that came back show it
  always. A row with a link leads to Claude, and *Details* to `/s/<id>`.
- **What is out of sight is not there**: not listed, and its `/s/<id>` a 404, even
  while a window shows the archive.
- **A project's name is looked up, never used**: a name in an address is compared
  with the store's, and no path is made of it. `webpages.group_path` writes every
  address. Favorites and Chats have paths of their own, since a project can be
  called either.
- **`<id>` meets `SESSION_ID` before the store is asked.**
- **The link is `remotelink`'s, for `running` rows alone**: a transcript keeps its
  record after the session ends, and the link then leads nowhere. `/` reads none.
- **The banner reads the CLI's settings once a minute** (`REMOTE_CONTROL_S`): the
  managed file, then the user's (`claudemodels.cli_settings_read`, the one reader
  of the CLI's settings files). The CLI ignores a project's `true`, so a project
  is not asked (a `false` there is not seen); neither are `managed-settings.d` nor
  settings from a server.
- **Unset is not off, and shows nothing** (D48): the default that holds then (the
  organization's, or Claude Code's own) is in no file, and a file that cannot be
  read counts as unset. `webpages.REMOTE_CONTROL_OFF` has the two texts there are;
  the managed one never says `/config`, which would not work.
- `/` costs about 20 us a session on the main loop, 40 ms for 2000, nearly all of
  it `item_fields`; the pty table is asked once (`StoreFeed.running`). Nothing may
  be added per session that reads a file.

## What a phone starts

- **The form has no rule of its own.** Its boxes are `newchat.effective_sandbox` and
  `effective_worktree`, its models `claudemodels.grouped_models`, its defaults
  `cli_default_model` and `cli_default_effort` for the folder: what the window's
  screen asks. A choice the window grows is added there, then here.
- **Where a prompt ends.** Refused by the form or by `start_unparented`: on the page,
  in the form (422; for a project that has left the list, a page that quotes it), and
  a draft by then (below).
  Taken: typed, or a draft. A spawn with no parent keeps its prompt whatever goes
  wrong (`_Spawn._unsent`), where an agent's failed start_session keeps none, since
  the agent has it. The prompt is the one field let past `FIELD_MAX`, so that too
  long a one comes back too; a body past `BODY_MAX` is closed before any form is
  read, and only the browser's Back has it then. `_Spawn.kept` is None until the
  prompt is typed or kept, and False when its draft could not be written: the
  launch's page then has the prompt in a read-only box, and does not reload itself.
- **`STILL_STARTING`, `NO_ID` and `SENT_NO_ID` are answers, not failures**
  (`startsession.GOING_ON`): the session is there. One that ends after such an answer
  has its page's text from `Launch.failed`, off the spawn.
- **Twice is once** (`Launcher._already`): the page's `once` and every other field the
  same is the launch there is. One that failed is tried again. A resume needs none
  of it: the service refuses a second CLI, and that is a 303 to the session.
- **An unticked box is not in a form**, so `boxes` says which the form had. One it had
  not (the sandbox's probe lands late) has its default: a project that is sandboxed
  never starts a session outside by that.
- **Trust is written last**, after everything else is checked, and only with the box
  ticked. A chat's folder is made after the checks, and removed with `os.rmdir` while
  nothing was started in it.
- **Sandboxed or not at all, for the phone alone.** Where no box can be made the
  service starts the session with none, and its warning is painted in a terminal the
  phone does not see. So a spawn with no parent is `strict_sandbox`: with
  `session.sandboxed` false once it is up, or right before the prompt would be typed
  (a worktree that is refused is a second launch, with its box settled again), the
  prompt is a draft and the pty is closed (`_Spawn._no_box`). A resume is closed the
  same way (`Launcher._awaits_box`), looked at until its launch is typed: a worktree
  that is gone is checked out first, and the box made after it. The session's record
  keeps its sandbox and its box. An agent's start_session and the window go on as
  they did.
- **Add project keeps off what touches a tree of ours** (`own_trees`: the CLI's
  directory and Collins' own, with this service's overrides): the tree, all in it and
  all above it, since a trust is inherited. A new place Collins keeps files in goes
  there. What is trusted is `trust.trust_root`, the folder the form asks about.
- **The CLI's settings are read once for a form** (`cli_settings`, handed to
  `cli_default_model` and `cli_default_effort`), not once for each model.
- **A launch is the device's that made it**, in memory, 30 minutes, 50 of them. The
  page reloads itself with a `<meta refresh>` until it has something to say, a minute
  at most from when the session is spawned (a queue's wait is not counted).
- **The form's trust box is not there for what touches a tree of ours**
  (`_may_trust`, the rule above): the page says to trust it in a window, and a posted
  `trust` counts for nothing. A project of a window's can be the home folder.
- **`newsession.js` has no text**: each is a `data-` attribute of the page. With
  scripting off every level is listed and those the picked model lacks say so. The
  server's check is the rule either way.
- **The catalog is asked for on a thread**, at most every five minutes
  (`MODELS_AGAIN_S`): with nothing cached, `claudemodels` itself asks at every call.
  It reads the CLI's login, so a check that opens a project's page sets
  `COLLINS_CLAUDE_CREDENTIALS`, or it asks with the person's own.

## Drafts: the user's own writing, from two sides

§3.8a of the spec has a table of writers and moments. **A case that is no row of it is
a question for the spec's author, not a guess**: a wrong one loses text and nobody
notices. The records are the window's (`collins-composer-and-new-chat`).

- **A save is never refused for a conflict**: `decide` applies it, or puts it in a
  draft of its own and the reply says which (`copied`). One function serves the
  script's `/drafts/save`, the form of a browser with no script and a Start that came
  back. The page's `base` is `newchat.draft_fingerprint` of what it last saw: what a
  person edits, so a window that moves a panel is no conflict.
- **Two saves of one page cross** (the one sent as the page is hidden, beside one in
  flight), and a reply gets lost: `Desk._pages` remembers where each served page's
  last save went, by the form's `once` word and the script's `seq`. After a restart
  `base` alone decides, and the worst of it is a copy.
- **A page goes on in the copy kept of its own draft** (`copied: "moved"`), which
  `ServiceCore.draft_copies` (`webdrafts.Copies`, draft id to copy id) knows. Do not
  look for it by folder and text: every draft of a project has the same folder, and
  two that read the same would become one. A restart forgets it: a third draft.
- **The mark `web: true`** says that no window has shown this text. Every write from
  the web sets it, `_req_state_set` strips it from every client's write, and a window
  says "I show it" by writing the record it opened. A client's write over a marked
  text it does not begin with, or a removal, keeps the text as a draft first, with a
  notification. `before_client_write` fails no write of a window, whatever happens,
  and a write it fails on still loses the mark (`ServiceCore._unseen_drafts`).
- **That copy of a chat's draft names the chat's folder**: the hook makes none. No
  chat that is trashed or deleted takes the folder from another session
  (`SessionStore._trash_chat_dirs`, `SessionStore.delete`), and a start makes it again.
- **A failed `state.json` write is rolled back in memory** (`Desk._write`), or the same
  save sent again would be a conflict with itself.
- **Start removes the draft only if it is still what the page saw**, and starts
  nothing for one that is gone. Every form that comes back is saved first.
- **The script does not submit without an answer**: a page replaced by a failed POST
  comes back from Back with an empty box (`no-store`). It does after a 400, 409, 429
  or 500, since the form has the text and the server keeps it.
- **`keepalive` takes 64 KiB** and refuses more outright, so a longer body goes
  without (`KEEPALIVE_MAX`). That one is lost if the page is really unloaded.

## Rules that hold for every later PR

- Never a plain-HTTP listener, or a key kept that can sign a certificate. A bind on
  every address (`*`, `0.0.0.0`) and a list of everybody (`*`) are the person's to
  write (the user's ruling, 2026-12-27) and never a default.
- Every response goes through `_respond` or `_refuse`, which put `HEADERS` on it.
  The policy forbids inline script and style: a page has neither, nor anything
  from another origin. A page works with scripting off.
- No GET changes anything.
- Everything that goes into a page is escaped by `_h`; a translated string by
  `_t`. A page is written in the browser's language (`language_for`), so its
  strings are `N_` and never `_`, which would be the service's own.
- An iPhone step says it is untested until it is not.
- The debug API lets a check shorten the two timeouts with `COLLINS_WEB_IDLE_S`
  and `COLLINS_WEB_TOTAL_S`. Nothing else may be loosened by the environment.

## Testing it

| What | Where |
| --- | --- |
| both handlers, the accept, the sweep, the settings' life, on fakes (headers and addresses are libsoup's and Gio's own) | `tests/test_web_routes.py` |
| the lists, on a real store / the pages, on hostile text | `tests/test_weblists.py` / `tests/test_webpages.py` |
| the form's defaults, each road of a prompt, a launch's states, a resume, a path | `tests/test_weblaunch.py` |
| every row of the drafts' decision, the page memory, a window's writes through a real `ServiceCore` | `tests/test_webdrafts.py` |
| the window's half of the drafts: the mark cleared, no copy, an unchanged screen | `scripts/check_new_chat.py` |
| the phone's list is the sidebar's: a real window and a paired phone | `scripts/check_web_sidebar.py` |
| the rules / the certificate | `tests/test_webauth.py` / `tests/test_webcert.py` |
| the words | `tests/test_webstatus.py` |
| the real thing: sockets, TLS, pairing, the lists, a session started, a draft saved and started, a chat, a resume, `--web-pair`, a revoke and a renewal, the log, memory, descriptors | `scripts/check_web_listener.py` (45 s, no window) |
| the notification in a window | `scripts/check_tabless_notifications.py` |
| `--web-pair`'s, `--web-devices`' and `--web-unpair`'s text | `tests/test_service_main.py` |
| Preferences: the status, a problem that goes, the phones, a renewal, the QR code read back, the family gone | `scripts/check_prefs_web.py` (20 s) |
| no box reaches it | `tests/test_sandboxplan.py` |
| the published `web.*` | the kit's families check (`conformance/`) |

- **Ports come from the kernel** (`free_port`), never from a constant: other
  sessions run checks at the same time, and one could take it in between, so
  `serve` tries again.
- A phone is `scripts/web_client.py`'s `Phone`, whose TLS trusts the certificate
  alone, as a phone that installed it does, and which sends the headers a browser
  sends (`browser_headers`; the route tests' fake request uses it too). A bare
  `http.client` POST is the "no browser" case and a 403. When a header starts to
  matter, measure a real browser and put it there first.
- **The script is tested in a browser by hand**: no test runs it. Firefox's
  `geckodriver` does, headless, with `acceptInsecureCerts` and a scratch service on
  loopback; do so again after a change to it.
- From the machine itself, only an address listed by itself is served. On
  loopback list `127.0.0.1`, not `127.0.0.0/8`.
