---
name: collins-web-interface
description: >-
  How the web interface works in Collins: the HTTPS listener inside
  collins-service that serves a phone's browser on a private network
  (service/web.py, WebFront). Covers the settings and the listener's life, the
  certificate it makes with openssl (webcert.py), the source gate before TLS and
  the "machine itself" rule, the host, cookie, CSRF, pairing-code and rate rules
  (webauth.py), the body and connection bounds, the pages with no JavaScript
  (webpages.py), web.status and its words (webstatus.py), the Preferences group.
  Use when changing any of those modules, adding a route, a page or a header,
  adding a problem or a web.* request, building a later PR of
  ~/specs/collins/mobile-web.md on top, or debugging "Not listening", "Refusing
  everybody", a phone that is closed before any page, a certificate a phone
  trusted and no longer does, or a 421.
---

# The web interface

`~/specs/collins/mobile-web.md` is the design. Built so far: the listener, its
gate and the certificate's pages (PR-W2). Pairing, the session pages and the
status, QR code and device list in Preferences come in the PRs after; the rules
they need are written and tested in `webauth.py` already.

It is the only thing of Collins' that listens on a network, and it runs **on the
main loop of the process that owns every session's pty**. Nothing in it may
block, raise out of a callback, or leave a descriptor behind.

## Who owns what

| Module | What |
| --- | --- |
| `service/web.py` | `WebFront`: the settings, the accept loop, both handlers, the routes, `status()`. The one module here with Gio and Soup |
| `webauth.py` | The rules, pure: `bind_allowed`, `parse_sources`, `source_allowed`, `address_is_own`, `host_allowed`, `SourceBuckets`; and for pairing, `DeviceBook`, `DeviceFile`, `PairingCodes`, cookies, CSRF |
| `webcert.py` | The certificate: `ensure` (blocks: openssl), `web_dir`, `der_from_pem`, `fingerprint`, `mobileconfig` |
| `webpages.py` | The pages: strings in, HTML out. No Soup, no service object |
| `webstatus.py` | `web.status` in words, for `--check` (no window shows them yet; nor the fingerprint, which is `openssl x509` on `cert.pem`, as the guide has it) |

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
- A bind that fails (`listen`) is tried again every 60 s, a certificate that
  fails (`openssl`, `cert`) once a day or on the next settings change, which
  the `openssl` sentence tells the user to make.
- `status()["problem"]` is one of `protocol.WEB_PROBLEMS`. A new one needs its
  sentence in `webstatus.PROBLEMS` (a test holds the two together) and
  `docs/api/`.

## Collins accepts, libsoup serves

The `Soup.Server` never listens. `Gio.SocketService` accepts, `_admit` decides, and
only then is the connection wrapped in TLS and given to `accept_iostream`.
Measured on libsoup 3.6.6 and glib-networking:

- **One response per connection.** Such a server closes after the first, whatever
  the client asks. Nothing may come to depend on keep-alive, and a long poll costs
  a handshake each time.
- **An early handler's status does not stop libsoup reading the body**, into
  memory. So `_on_early` calls `_bound_body` for *every* request: only an accepted
  POST's body is kept, everything else is `set_accumulate(False)`, and past
  `BODY_MAX` (128 KiB) the connection is closed with no answer. A request whose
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

## Rules that hold for every later PR

- Never a plain-HTTP listener, a wildcard or public bind, or a certificate that
  can sign another.
- Every response goes through `_respond` or `_refuse`, which put `HEADERS` on it.
  The policy forbids inline script and style: a page has neither, nor anything
  from another origin.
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
| the rules / the certificate | `tests/test_webauth.py` / `tests/test_webcert.py` |
| the words | `tests/test_webstatus.py` |
| the real thing: sockets, TLS, memory, descriptors | `scripts/check_web_listener.py` (14 s, no window) |
| no box reaches it | `tests/test_sandboxplan.py` |
| the published `web.status` | the kit's families check (`conformance/`) |

- **Ports come from the kernel** (`free_port`), never from a constant: other
  sessions run checks at the same time, and one could take it in between, so
  `serve` tries again.
- A phone is `ssl.create_default_context(cafile=<the certificate>)`: verifying
  against it alone is what a phone that trusts it does.
- From the machine itself, only an address listed by itself is served. On
  loopback list `127.0.0.1`, not `127.0.0.0/8`.
