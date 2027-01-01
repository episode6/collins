# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The web interface's listener: `WebFront`, the one thing of Collins' that
listens on a network (`~/specs/collins/mobile-web.md` §3.2, §3.4 to §3.6).

It runs on the main loop of the process that owns every session's terminal, so
nothing here waits: the certificate (`webcert.ensure`, which runs openssl) is a
worker thread's, one call at a time, and everything else is GLib's.

**Collins accepts, libsoup serves.** The `Soup.Server` never listens. A
`Gio.SocketService` accepts, and `_on_incoming` hands on only a connection that
`_admit` lets through: from an allowed source, and one of at most
`CONNECTIONS_MAX`. Any other is closed there, before TLS, so it learns nothing
but that somebody closed it. What follows from a `Soup.Server` used this way
(measured on libsoup 3.6.6):

- **one response per connection**, whatever the client asks; nothing may come
  to depend on keep-alive;
- **an early handler's answer does not stop libsoup reading the body**, and it
  reads into memory. `_bound_body` is therefore called for every request, as it
  starts: nothing but an accepted POST's body is kept (`_on_early`), and a
  connection is closed, with no answer, once more than `BODY_MAX` bytes of body
  have come down it;
- **a request whose query is not UTF-8 reaches neither handler**: PyGObject
  cannot hand it over, and libsoup answers a bare 500. Nothing that must hold for
  every request may be left to a handler.

A connection ends by itself after `CONNECTION_IDLE_S` without a byte and, for
the client that drips them, `CONNECTION_TOTAL_S` after it was accepted
(`ATTACHMENT_TOTAL_S` for one a paired phone is being sent an attachment on).

A request meets `_on_early` first (after its headers): the source again, the
`Host`, the method, whose page a POST is from, the body's declared size, the
rate. `_on_request` serves what is left. Neither lets an exception out, and
every response carries `HEADERS`.

**A phone is let in by its cookie** (§3.4), which it gets for a pairing code
that only the API mints (`pair`, the `web.pair` request). `_route` asks for a
paired device on every path that is not in `_public`; without one the answer is
`/pair`, whatever was asked for, and whether the path exists is not said; with
one, `/pair` itself answers `/` and leaves the code alone. Every POST but
`/pair`'s carries the device's `csrf` field. A pairing, and a pairing lock, is
told to the person (`notify`: a row, and the notify command when no window is
there to show it): an agent on the machine can mint a code too. A code, a token
and a cookie are in no log line and no notification; so no query, `Referer` or
body is logged.

**The lists** are `weblists`' dicts, made from the store on each request, and
`webpages`' HTML. The one transcript read is a running session's for its link
(`self.links`, bounded by `remotelink.LinkCache`), for the sessions of the page
that is asked for alone.

What is wrong is a word in `status()["problem"]`, which Preferences,
`collins-service --check` and `--web-pair` turn into a sentence (`webstatus`).
Some of them still serve: "no-sources" and "sources" refuse every request,
"nonlocal-bind" says that this kernel lets a program bind any address, so that
every source counts as the machine itself and only the addresses listed one by
one are let in, and "openssl" or "cert" with a listener there is a renewal that
failed (`renew_certificate`), the certificate before it still served.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup  # noqa: E402

from .. import newchat, qrrender, remotelink, webauth, webcert, webicons, webpages  # noqa: E402
from ..api import protocol  # noqa: E402
from ..i18n import N_  # noqa: E402
from ..models import CHATS_GROUP, FAV_GROUP  # noqa: E402
from . import webattachments, webdrafts, weblaunch, weblists, webprojecticons  # noqa: E402

log = logging.getLogger(__name__)

SETTINGS = frozenset({"web_enabled", "web_bind", "web_port", "web_allowed_sources", "web_names"})
PORT_MIN, PORT_MAX = 1024, 65535

CONNECTIONS_MAX = 32
CONNECTION_IDLE_S = 30
CONNECTION_TOTAL_S = 60
ATTACHMENT_TOTAL_S = 600  # for one that carries a file: 50 MiB over a slow network
ATTACHMENTS_MAX = 8  # threads at once that read attachments
# Bytes of attachments in memory: those being sent, and a whole file for each
# thread that reads. Past it no other is read.
ATTACHMENTS_HELD_MAX = ATTACHMENTS_MAX * webattachments.SIZE_MAX
SWEEP_S = 10  # how often the connections are held to CONNECTION_TOTAL_S
JSON = "application/json"
BODY_MAX = 512 * 1024  # the longest prompt, each byte of it percent-encoded
FORM = "application/x-www-form-urlencoded"
FIELD_MAX = 32_768  # characters in one field of a form
FIELDS_MAX = 32

LISTEN_RETRY_S = 60
DEVICES_RETRY_S = 60  # how often a revoke that could not be saved is tried again
DAY_S = 86_400
ADDRESS_LOOK_S = 60  # how often a listener on every address looks which it has
REFUSED_LOG_S = 60  # one line per refused address in this long
REFUSED_LOG_MAX = 256  # addresses remembered for it
REMOTE_CONTROL_S = 60  # how long the CLI's setting is believed

SESSION_ID = re.compile(r"[0-9a-fA-F-]{36}")

# A documentation address, which no machine holds: `own` saying yes to it says
# yes to everything (§3.2 rule 4a).
NOBODYS_ADDRESS = "192.0.2.1"

PROBLEM_BIND = "bind"
PROBLEM_PORT = "port"
PROBLEM_NO_SOURCES = "no-sources"
PROBLEM_SOURCES = "sources"
PROBLEM_NONLOCAL_BIND = "nonlocal-bind"
PROBLEM_LISTEN = "listen"
PROBLEM_CERT_ADDRESS = "cert-address"
# and webcert's two, PROBLEM_OPENSSL and PROBLEM_CERT

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; "
        "manifest-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",  # "no-referrer" makes our own forms' `Origin` "null"
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    # What libsoup does here anyway, said so that no client waits for more.
    "Connection": "close",
}
HTML = "text/html; charset=utf-8"
# A project's icon is a repository's file. It is drawn as a picture, where
# nothing in it runs or fetches; opened by its address it is a document, so it
# is sandboxed there and may load nothing but what it carries: its own styles
# and the PNG the gate lets it embed (`projecticons.usable_icon_bytes`).
ICON_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox",
}
# Asked for by its version, it is the browser's to keep: a list of projects is
# otherwise a connection for each, every time, and twenty a second are answered.
# It is the one thing a phone keeps past its pairing, so for a week and no more.
ICON_HEADERS_KEPT = {**ICON_HEADERS, "Cache-Control": "private, max-age=604800, immutable"}

# What the person is told. The device's name goes last: the phone chose it, and
# there it cannot pass for the address.
PAIRED_MSGID = N_("A device was paired with the web interface from {source}: {name}")
LOCKED_MSGID = N_("Pairing with the web interface is paused: 10 wrong codes, the last from {source}")


def url_for(bind: object, port: int) -> str:
    """The address to open: an IPv6 one in brackets."""
    return f"https://[{bind}]:{port}/" if getattr(bind, "version", 4) == 6 else f"https://{bind}:{port}/"


def reached_at(bind: webauth.Address) -> webauth.Address:
    """The address to open for a listener on *bind*: itself, or for one on
    every address the machine's own on its default route."""
    return webauth.machine_addresses(bind)[0] if bind.is_unspecified else bind


@dataclass(frozen=True)
class Settings:
    """The five settings, read: `bind`, `port` None when they are not usable,
    `networks` None when the list does not parse."""

    enabled: bool = False
    bind: webauth.Address | None = None
    port: int | None = None
    networks: tuple[webauth.Network, ...] | None = ()
    names: str = ""

    @property
    def certificate(self) -> tuple:
        """What the certificate is made for."""
        return self.bind, tuple(webauth.valid_names(self.names))


@dataclass(frozen=True)
class Certificate:
    """The certificate to serve, or why there is none."""

    result: webcert.Result
    bind: webauth.Address | None = None
    tls: Gio.TlsCertificate | None = None
    anchor: bytes = b""  # the authority that signed it, as DER: what a phone trusts


@dataclass(frozen=True)
class _Asked:
    """What a route answers from, beside the message: the address's query, the
    `name` in its path (a project's, a session's id), the `ref` of an attachment
    in it, and the paired device that asks, with its token ("" and "" on a public
    path)."""

    query: dict[str, str]
    device: str = ""
    token: str = ""
    name: str = ""
    ref: str = ""


class _BadForm(Exception):
    """A posted body that is no form."""


@dataclass(frozen=True)
class _Tracked:
    conn: Gio.SocketConnection
    peer: tuple[str, int]
    since: float
    total: float = 0  # how long it may last; 0 for what every connection may
    held: int = 0  # bytes of an attachment that libsoup keeps until they are sent


def _peer(remote: object) -> tuple[str, int] | None:
    """The address and port of a connection's other end; None for anything
    but an internet address."""
    if not isinstance(remote, Gio.InetSocketAddress):
        return None
    return remote.get_address().to_string(), remote.get_port()


def _on_thread(work: Callable[[], object], landed: Callable[[Any], None]) -> None:
    """Run *work* on a thread and *landed*, with what it returned, on the main
    loop: at the default priority, since the idle one may never come."""

    def run() -> None:
        result = work()

        def land() -> bool:
            landed(result)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(land, priority=GLib.PRIORITY_DEFAULT)

    threading.Thread(target=run, name="collins-web-worker", daemon=True).start()


def debug_seconds(name: str, default: float, debug: bool) -> float:
    """*default*, or a check's own number, read only beside the debug API."""
    if debug:
        try:
            return max(0.1, float(os.environ[name]))
        except (KeyError, ValueError):
            pass
    return default


class WebFront:
    """See the module docstring. Built with the service's core and inert until
    `start`; every method is the main loop's."""

    def __init__(
        self,
        webdir: str | os.PathLike,
        get_setting: Callable[[str], Any],
        *,
        own: Callable[[webauth.Address], bool] = webauth.address_is_own,
        ensure: Callable[..., webcert.Result] = webcert.ensure,
        run: Callable[[Callable[[], object], Callable[[Any], None]], None] = _on_thread,
        clock: Callable[[], float] = time.monotonic,
        notify: Callable[[str, dict[str, str]], object] = lambda _msgid, _args: None,
        feed: Callable[[], Any] = lambda: None,
        core: Any = None,
        debug: bool = False,
    ) -> None:
        """*own* says whether the machine holds an address, at accept and again
        for each request; *run* is the worker; *notify* tells the person, with a
        msgid and its args; *feed* is the store's `StoreFeed`, once there is
        one; *core* is the `ServiceCore`, which starts the sessions."""
        self.webdir = Path(webdir)
        self._get_setting = get_setting
        self._own = own
        self._ensure_certificate = ensure
        self._run = run
        self._clock = clock
        self.idle_s = debug_seconds("COLLINS_WEB_IDLE_S", CONNECTION_IDLE_S, debug)
        self.total_s = debug_seconds("COLLINS_WEB_TOTAL_S", CONNECTION_TOTAL_S, debug)
        self.sweep_s = min(SWEEP_S, self.total_s)

        self.running = False
        self.settings = Settings()
        self._failure: tuple[str, str] = ("", "")  # why there is no listener, and the detail
        self._logged_failure: tuple[str, str] = ("", "")  # a retry repeats itself every minute
        self._nonlocal_bind = False
        self._warned_nonlocal = False
        self._ensuring = False
        self._renew = False  # another certificate is wanted, whatever there is
        self._renewing = False  # and that is what is being made
        self._not_renewed: tuple[str, str] = ("", "")  # why the last renewal made none
        self._certificate: Certificate | None = None  # the one served
        self._server: Soup.Server | None = None
        self._service: Gio.SocketService | None = None
        self._serving: tuple[webauth.Address, int] | None = None  # where the listener is
        self._connections: list[_Tracked] = []
        self._refused: OrderedDict[str, float] = OrderedDict()  # address -> its last log line
        self._buckets = webauth.SourceBuckets(clock=clock)
        self._notify = notify
        self._device_file = webauth.DeviceFile(self.webdir / webcert.DEVICES_FILE)
        self.devices = webauth.DeviceBook(
            self._device_file.read, self._write_device, pending=self._device_file.pending
        )
        self.codes = webauth.PairingCodes(on_locked=self._on_locked)
        self._feed = feed
        self.links = remotelink.LinkCache()
        self.icons = webprojecticons.Shelf(run, clock)
        self._core = core
        self._transcripts = webattachments.Transcripts()
        self._reading = 0  # threads that read attachments
        self.launcher = weblaunch.Launcher(core, clock)
        self._remote_control: tuple[float, str] | None = None  # when it was read, and what it was
        # By path, then method. A path that is not public is a paired device's
        # to ask for. The `*` is a name (`_find`).
        self._public: dict[str, dict[str, Callable]] = {
            "/pair": {"GET": self._pair_page, "POST": self._pair},
            "/cert": {"GET": self._cert_page},
            "/collins.crt": {"GET": self._cert_file},
            "/collins.mobileconfig": {"GET": self._cert_profile},
            "/static/app.css": {"GET": self._css},
            # Public, since a browser asks for a manifest without the cookie, and a
            # home screen may ask for its icons so.
            webpages.MANIFEST_PATH: {"GET": self._manifest},
            webpages.ICON_512_PATH: {"GET": lambda msg, _asked: self._icon(msg, webicons.ICON_512)},
            webpages.MASKABLE_ICON_PATH: {"GET": lambda msg, _asked: self._icon(msg, webicons.MASKABLE_512)},
            webpages.ICON_PATH: {"GET": lambda msg, _asked: self._icon(msg, webicons.ICON_192)},
            webpages.TOUCH_ICON_PATH: {"GET": lambda msg, _asked: self._icon(msg, webicons.TOUCH_ICON_180)},
        }
        self._paired: dict[str, dict[str, Callable]] = {
            "/": {"GET": self._home},
            "/favorites": {"GET": lambda msg, asked: self._group(msg, asked, FAV_GROUP)},
            "/chats": {"GET": lambda msg, asked: self._group(msg, asked, CHATS_GROUP)},
            "/chats/new": {"POST": lambda msg, asked: self._new_session(msg, asked, CHATS_GROUP)},
            "/p/*": {"GET": lambda msg, asked: self._group(msg, asked, ("proj", asked.name))},
            "/p/*/icon": {"GET": self._project_icon},
            "/p/*/new": {"POST": lambda msg, asked: self._new_session(msg, asked, ("proj", asked.name))},
            "/s/*": {"GET": self._session},
            "/s/*/attachments": {"GET": self._attachments},
            "/s/*/attachments/*": {"GET": self._attachment},
            "/s/*/resume": {"POST": self._resume},
            "/s/*/opened": {"POST": self._opened},
            "/launch/*": {"GET": self._launch},
            "/drafts/save": {"POST": self._save_draft},
            "/drafts/save-form": {"POST": self._save_draft_form},
            "/drafts/*/delete": {"GET": self._delete_page, "POST": self._delete_draft},
            "/projects/new": {"GET": self._project_page, "POST": self._add_project},
            "/static/newsession.js": {"GET": partial(self._script, webpages.NEW_SESSION_JS)},
            "/static/opened.js": {"GET": partial(self._script, webpages.OPENED_JS)},
            "/logout": {"POST": self._logout},
        }
        self._retry_source = 0
        self._sweep_source = 0
        self._daily_source = 0
        self._address_source = 0  # there only while it listens on every address
        self._devices_source = 0  # there only while a revoke is unsaved

    # -- the settings and the listener's life (§3.2)

    def start(self) -> None:
        self.running = True
        self.apply_settings()

    def stop(self) -> None:
        """No listener, no connection, no timer; a certificate still being made
        lands on nothing. And no revoke left unsaved."""
        self.running = False
        try:
            self._close_listener()
            self._stop_timer("_daily_source")
        finally:
            self._settle_devices()

    def _read_settings(self) -> Settings:
        def text(key: str) -> str:
            value = self._get_setting(key)
            return value if isinstance(value, str) else ""

        port = self._get_setting("web_port")
        usable = isinstance(port, int) and not isinstance(port, bool) and PORT_MIN <= port <= PORT_MAX
        networks = webauth.parse_sources(text("web_allowed_sources"))
        return Settings(
            enabled=self._get_setting("web_enabled") is True,
            bind=webauth.bind_allowed(text("web_bind")),
            port=port if usable else None,
            networks=None if networks is None else tuple(networks),
            names=text("web_names"),
        )

    def apply_settings(self) -> None:
        """Make the listener what the settings say: at the start, and whenever
        one of `SETTINGS` changes."""
        if not self.running:
            return
        before, wanted = self.settings, self._read_settings()
        self.settings = wanted
        if wanted.bind is None or wanted.port is None or wanted.certificate != before.certificate:
            self._renew = False  # asked for another address, or for none there is now
        self._failure = self._not_renewed = ("", "")
        if self._certificate is not None and self._certificate.bind != wanted.bind:
            self._certificate = None  # another address's
        if not wanted.enabled:
            self._renew = False
            self._close_listener()
            self._stop_timer("_daily_source")
            return
        if not self._daily_source:
            self._daily_source = GLib.timeout_add_seconds(DAY_S, self._daily)
        self._look_for_nonlocal_bind()
        if wanted.bind is None:
            self._fail(PROBLEM_BIND)
        elif wanted.port is None:
            self._fail(PROBLEM_PORT)
        else:
            if self._serving != (wanted.bind, wanted.port):
                self._close_listener()
            self._ensure()

    def _fail(self, problem: str, detail: str = "") -> None:
        """No listener, for this reason."""
        self._close_listener()
        self._failure = (problem, detail)
        if self._logged_failure != self._failure:
            self._logged_failure = self._failure
            log.warning("web interface: not listening (%s)%s", problem, f": {detail}" if detail else "")

    def _look_for_nonlocal_bind(self) -> None:
        self._nonlocal_bind = self._is_own(NOBODYS_ADDRESS)
        if self._nonlocal_bind and not self._warned_nonlocal:
            self._warned_nonlocal = True
            log.warning(
                "web interface: this machine lets a program bind any address (net.ipv4.ip_nonlocal_bind?), "
                "so every source counts as the machine itself: only addresses listed one by one are let in"
            )

    def _is_own(self, address: str) -> bool:
        try:
            return bool(self._own(webauth.parse_address(address)))
        except Exception:
            log.exception("web interface: whether an address is this machine's could not be told")
            return True

    def _daily(self) -> bool:
        """An expired certificate serves nobody, so it is made again here as at
        a start; and a sysctl may have changed."""
        try:
            self._look_for_nonlocal_bind()
            if self.settings.bind is not None and self.settings.port is not None:
                self._ensure()
        except Exception:
            log.exception("web interface: the daily look failed")
        return GLib.SOURCE_CONTINUE

    # -- the certificate (§3.3)

    def _ensure(self) -> None:
        """Have the certificate for the settings, then listen. One at a time:
        what is asked meanwhile is seen when this one lands."""
        if self._ensuring:
            return
        self._ensuring = True
        renew, self._renew = self._renew, False
        self._renewing = renew
        asked = self.settings
        try:
            self._run(lambda: self._obtain(asked, renew), lambda got: self._obtained(asked, got, renew))
        except Exception as err:  # no thread to be had
            self._ensuring = self._renewing = False
            self._no_certificate(webcert.PROBLEM_CERT, str(err), renew)

    def renew_certificate(self) -> bool:
        """`web.renew-cert`: have another certificate made for the same address
        and names, and serve it from the next connection on. Whoever trusted
        the old one has to trust it again; who is paired stays so. At once, the
        making is the worker's: `status` tells of it, by another fingerprint or
        a problem. Where there is none to serve meanwhile, it says what it says
        of any start: not listening, and no problem yet. False, with nothing
        done, when the settings name no address to make one for."""
        wanted = self.settings
        if not self.running or not wanted.enabled or wanted.bind is None or wanted.port is None:
            return False
        self._not_renewed = ("", "")
        if self._certificate is None:
            self._failure = ("", "")  # why the last try made none
        if not self._renewing:  # asked for twice, one is made
            self._renew = True
            self._ensure()
        return True

    def _no_certificate(self, problem: str, detail: str, renewing: bool) -> None:
        """None could be made. A renewal leaves the one there is, which was
        never touched, to go on serving."""
        self._renew = False
        if renewing and self._certificate is not None:
            self._not_renewed = (problem, detail)
            log.warning("web interface: the certificate was not renewed (%s): %s", problem, detail)
            return
        self._certificate = None
        self._fail(problem, detail)

    def _obtain(self, asked: Settings, renew: bool = False) -> Certificate:
        """The worker's half: blocks, touches nothing of this object's that
        changes, and never raises."""
        try:
            result = self._ensure_certificate(self.webdir, asked.bind, asked.names, renew=renew)
            if not result.ok:
                return Certificate(result)
            tls = Gio.TlsCertificate.new_from_files(str(result.cert), str(result.key))
            anchor = webcert.der_from_pem(result.anchor.read_text(encoding="ascii"))
            return Certificate(result, asked.bind, tls, anchor)
        except Exception as err:
            log.exception("web interface: no certificate")
            return Certificate(webcert.Result(ok=False, problem=webcert.PROBLEM_CERT, detail=str(err)))

    def _obtained(self, asked: Settings, got: Certificate, renewed: bool = False) -> None:
        self._ensuring = self._renewing = False
        wanted = self.settings
        if not self.running or not wanted.enabled or wanted.bind is None or wanted.port is None:
            return
        if asked.certificate != wanted.certificate:
            self._ensure()  # the settings moved while it was made
            return
        if got.tls is None:
            self._no_certificate(got.result.problem, got.result.detail, renewed)
            return
        self._failure = ("", "")
        if got.result.made:
            self._not_renewed = ("", "")
        self._certificate = got  # every later accept's
        if got.result.made:
            log.info("web interface: made a certificate for %s", ", ".join(got.result.sans))
        self._listen()
        if self._renew:  # asked for while this one was made
            self._ensure()
        elif not renewed:  # never at once after a renewal: that would be a loop
            self._look_at_address()

    def _missing_address(self) -> str:
        """The address to open, when the certificate served is not for it (a
        listener on every address, and one the machine got since), else ""."""
        if self._serving is None or self._certificate is None or not self._serving[0].is_unspecified:
            return ""
        address = str(reached_at(self._serving[0]))
        return "" if f"IP:{address}" in self._certificate.result.sans else address

    def _look_at_address(self) -> None:
        """Another certificate for an address that came later, while no phone is
        paired: one made before there was a network is nobody's yet. With one
        paired it is the user's to renew (`PROBLEM_CERT_ADDRESS`)."""
        if self._ensuring or self._not_renewed[0] or not self._missing_address():
            return
        if not self._device_file.read():
            self.renew_certificate()

    def _on_address_look(self) -> bool:
        try:
            self._look_at_address()
        except Exception:
            log.exception("web interface: the look at the machine's addresses failed")
        return GLib.SOURCE_CONTINUE

    # -- listening

    def _listen(self) -> None:
        settings = self.settings
        if self._service is not None or settings.bind is None or settings.port is None:
            return
        self._stop_timer("_retry_source")
        service = Gio.SocketService()
        # GLib's is 10: past that a phone's burst waits a second for its SYN
        # to be sent again.
        service.set_backlog(CONNECTIONS_MAX)
        try:
            self._add_address(service, settings.bind, settings.port)
            if self._server is None:
                self._server = self._make_server()
        except Exception as err:  # GLib.Error: the port is taken, the address not here (yet)
            service.stop()
            service.close()
            self._fail(PROBLEM_LISTEN, getattr(err, "message", None) or str(err))
            self._retry_source = GLib.timeout_add_seconds(LISTEN_RETRY_S, self._retry)
            return
        service.connect("incoming", self._on_incoming)
        self._service = service
        self._serving = (settings.bind, settings.port)
        if settings.bind.is_unspecified:
            self._address_source = GLib.timeout_add_seconds(ADDRESS_LOOK_S, self._on_address_look)
        self._logged_failure = ("", "")
        log.info("web interface: listening on %s", url_for(settings.bind, settings.port))
        self._look_at_icons()

    @staticmethod
    def _add_address(service: Gio.SocketService, bind: webauth.Address, port: int) -> None:
        """Have *service* listen there. On `::` GLib hears IPv4 too, each peer
        by its plain address; with no IPv6 on the machine, `*` is IPv4's."""

        def add(address: str) -> None:
            where = Gio.InetSocketAddress.new_from_string(address, port)
            service.add_address(where, Gio.SocketType.STREAM, Gio.SocketProtocol.TCP, None)

        try:
            add(str(bind))
        except GLib.Error as err:
            if not bind.is_unspecified or bind.version != 6 or err.matches(
                Gio.io_error_quark(), Gio.IOErrorEnum.ADDRESS_IN_USE
            ):
                raise
            log.info("web interface: IPv4 alone, since :: could not be used: %s", err.message)
            add("0.0.0.0")

    def _make_server(self) -> Soup.Server:
        # A path comes as it was sent, its escapes undone here (`_find`): libsoup
        # would make a "%2F" in a name a slash, and what is no UTF-8 cannot
        # reach a handler at all.
        server = Soup.Server(raw_paths=True)
        server.connect("request-started", self._on_started)
        server.add_early_handler(None, self._on_early)
        server.add_handler(None, self._on_request)
        return server

    def _retry(self) -> bool:
        self._retry_source = 0  # `_listen` sets another if it fails again
        if self.running and self.settings.enabled and self._certificate is not None:
            self._failure = ("", "")
            self._listen()
        return GLib.SOURCE_REMOVE

    def _close_listener(self) -> None:
        """Stop listening and end every connection."""
        self._stop_timer("_retry_source")
        self._stop_timer("_sweep_source")
        self._stop_timer("_address_source")
        service, self._service, self._serving = self._service, None, None
        if service is not None:
            service.stop()
            service.close()
            log.info("web interface: no longer listening")
        connections, self._connections = self._connections, []
        for tracked in connections:
            self._close(tracked.conn)

    def _stop_timer(self, name: str) -> None:
        source = getattr(self, name)
        if source:
            setattr(self, name, 0)
            GLib.source_remove(source)

    # -- accepting

    def _on_incoming(self, _service, conn: Gio.SocketConnection, _source) -> bool:
        try:
            remote, local = conn.get_remote_address(), conn.get_local_address()
            if not self._admit(remote):
                self._close(conn)  # before any TLS: no handshake, no HTTP
                return True
            conn.get_socket().set_timeout(max(1, int(self.idle_s)))
            tls = Gio.TlsServerConnection.new(conn, self._certificate.tls)
            self._connections.append(_Tracked(conn, _peer(remote), self._clock()))
            if not self._sweep_source:
                self._sweep_source = GLib.timeout_add(int(self.sweep_s * 1000), self._on_sweep)
            # The handshake runs on a thread of GLib's task pool, which nothing
            # else in this process uses: 32 that stall hold up the next
            # handshake, and that a peer has gone, until the pool has grown or
            # the idle timeout ends them. Never the main loop.
            self._server.accept_iostream(tls, local, remote)
        except Exception:
            log.exception("web interface: a connection could not be taken")
            self._close(conn)
        return True

    def _admit(self, remote: object) -> bool:
        """Whether a connection from *remote* may go on to TLS."""
        self._prune()
        peer = _peer(remote)
        if peer is None:
            return False
        if not self._source_allowed(peer[0]):
            self._log_refused(peer[0], "is not an allowed source")
            return False
        if len(self._connections) >= CONNECTIONS_MAX:
            self._log_refused(peer[0], f"is one more than {CONNECTIONS_MAX} connections")
            return False
        return True

    def _source_allowed(self, address: str) -> bool:
        return webauth.source_allowed(address, self.settings.networks, self.settings.bind, self._own)

    def _log_refused(self, address: str, why: str) -> None:
        """Once a minute for each address."""
        now = self._clock()
        last = self._refused.get(address)
        if last is not None and now - last < REFUSED_LOG_S:
            return
        self._refused.pop(address, None)
        while len(self._refused) >= REFUSED_LOG_MAX:
            self._refused.popitem(last=False)
        self._refused[address] = now
        log.info("web interface: refused a connection: %s %s", address, why)

    def _prune(self) -> None:
        """Forget the connections that are closed, and close the ones that have
        lasted `total_s` (or their own `total`)."""
        now = self._clock()
        kept = []
        for tracked in self._connections:
            if tracked.conn.is_closed():
                continue
            if now - tracked.since >= (tracked.total or self.total_s):
                log.debug("web interface: a connection from %s took too long", tracked.peer[0])
                self._close(tracked.conn)
                continue
            kept.append(tracked)
        self._connections = kept

    def _on_sweep(self) -> bool:
        try:
            self._prune()
        except Exception:
            log.exception("web interface: the sweep failed")
        if self._connections:
            return GLib.SOURCE_CONTINUE
        self._sweep_source = 0
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _close(conn: Gio.IOStream) -> None:
        try:
            conn.close(None)
        except GLib.Error as err:
            log.debug("web interface: closing a connection: %s", err.message)

    # -- a request

    def _on_started(self, _server, msg: Soup.ServerMessage) -> None:
        """Before anything of a request is read. What libsoup answers with no
        handler asked is answered under this alone: a request it cannot read,
        and one whose query is no UTF-8, which cannot be handed to Python. One
        that cannot be put under it is not answered: its connection is closed."""
        try:
            self._bound_body(msg)
            self._dress(msg)
        except Exception:
            log.exception("web interface: a request could not be started")
            conn = self._connection_of(msg)
            if conn is not None:
                self._close(conn)

    def _on_early(self, _server, msg: Soup.ServerMessage, path: str, _query, *_args) -> None:
        """Everything the headers decide. A status set here is the answer:
        libsoup then leaves `_on_request` out."""
        began = self._clock()
        try:
            status = self._judge(msg)
        except Exception:
            log.exception("web interface: a request could not be judged")
            status = 500
        try:
            if self._connection_of(msg) is None:
                log.warning("web interface: refused a request whose connection is not known")
                status = status or 500  # a refused source learns no more for it
            elif status == 0 and msg.get_method() == "POST":
                msg.get_request_body().set_accumulate(True)
        except Exception:
            log.exception("web interface: a body could not be bounded")
            status = 500
        if status:
            self._refuse(msg, status)
            self._log_request(msg, path, began)

    def _judge(self, msg: Soup.ServerMessage) -> int:
        """The status to refuse the request with, or 0."""
        peer = _peer(msg.get_remote_address())
        if peer is None or not self._source_allowed(peer[0]):
            return 403
        headers, settings = msg.get_request_headers(), self.settings
        bind = settings.bind
        if bind is not None and bind.is_unspecified:
            local = _peer(msg.get_local_address())  # the address it came in on
            bind = local and local[0]
        if not webauth.host_allowed(headers.get_one("Host"), bind, settings.port, settings.names):
            return 421
        method = msg.get_method()
        if method not in ("GET", "POST"):
            return 405
        if method == "POST":
            if not self._own_page(headers):
                return 403
            if headers.get_encoding() != Soup.Encoding.CONTENT_LENGTH:
                return 411
            if not 0 <= headers.get_content_length() <= BODY_MAX:
                return 413
        return 0 if self._buckets.take(peer[0]) else 429

    @staticmethod
    def _own_page(headers: Soup.MessageHeaders) -> bool:
        """Whether a POST comes from a page of ours, which a browser says on
        every one: `Origin` is there and is this listener's, port and all (the
        `Host` was judged first), and `Sec-Fetch-Site`, where the browser has
        it, is "same-origin". A page elsewhere can make its `Origin` "null",
        never ours and never absent. It needs a referrer policy that lets our
        own pages name themselves (`HEADERS`)."""
        ours = f"https://{headers.get_one('Host').lower()}"
        if headers.get_list("Origin") != ours:
            return False
        return headers.get_list("Sec-Fetch-Site") in (None, "same-origin")

    def _connection_of(self, msg: Soup.ServerMessage) -> Gio.SocketConnection | None:
        peer = _peer(msg.get_remote_address())
        return next((tracked.conn for tracked in self._connections if tracked.peer == peer), None)

    def _bound_body(self, msg: Soup.ServerMessage) -> None:
        """Hold the request's body to `BODY_MAX` and keep none of it: see the
        module docstring. Past the bound the connection is closed, and there is
        no answer. With a connection that is none of ours nothing could be
        closed, and `_on_early` refuses the request."""
        msg.get_request_body().set_accumulate(False)
        conn = self._connection_of(msg)
        if conn is None:
            return
        came = 0

        # Nothing here may name `msg`: the message holds this handler.
        def count(message: Soup.ServerMessage, chunk: GLib.Bytes) -> None:
            nonlocal came
            came += chunk.get_size()
            if came > BODY_MAX and not conn.is_closed():
                peer = _peer(message.get_remote_address())
                log.info("web interface: closed a connection from %s: too long a body", peer and peer[0])
                self._close(conn)

        msg.connect("got-chunk", count)

    def _on_request(self, _server, msg: Soup.ServerMessage, path: str, query, *_args) -> None:
        began = self._clock()
        try:
            self._route(msg, path or "", query or {})
        except Exception:
            log.exception("web interface: a request failed")
            self._refuse(msg, 500)
        if msg.get_status():  # else a thread has it, and `_later` writes the line
            self._log_request(msg, path, began)

    def _find(self, path: str) -> tuple[dict[str, Callable] | None, str, str]:
        """A paired device's route for *path*, as it was sent, the name in it:
        one whole segment, whatever is in it, and the `ref` of an attachment.
        None for no route."""
        parts, name, ref = path.split("/"), "", ""
        named = parts[1] in ("p", "s", "launch") if len(parts) > 2 else False
        if named or (len(parts) == 4 and parts[1] == "drafts"):  # /drafts/save names none
            try:
                # A project's name can be half a surrogate pair (`group_path`).
                parts[2], name = "*", unquote(parts[2], errors="surrogatepass")
            except UnicodeDecodeError:
                return None, "", ""
        if len(parts) == 5 and parts[1] == "s" and webattachments.REF.fullmatch(parts[4]):
            parts[4], ref = "*", parts[4]
        elif "*" in parts[3:]:
            return None, "", ""
        return self._paired.get("/".join(parts)), name, ref

    def _route(self, msg: Soup.ServerMessage, path: str, query: dict[str, str]) -> None:
        methods, asked = self._public.get(path), _Asked(query)
        if methods is None or path == "/pair":
            cookie = msg.get_request_headers().get_list("Cookie")
            device = self.devices.check(cookie, self.settings.port)
            if device is not None:
                self.devices.touch(device)
            if (methods is None) == (device is None):
                # Nobody's cookie, or a paired browser about to pair again: that
                # would leave a row nobody can present. The code is not looked at.
                self._see_other(msg, "/pair" if device is None else "/")
                return
            if device is not None:
                _id, token = webauth.parse_cookie(cookie, self.settings.port)
                methods, name, ref = self._find(path)
                asked = _Asked(query, device, token, name, ref)
        if methods is None:
            self._refuse(msg, 404)
            return
        serve = methods.get(msg.get_method())
        if serve is None:
            self._refuse(msg, 405, allow=", ".join(methods))
            return
        try:
            serve(msg, asked)
        except _BadForm:
            self._refuse(msg, 400)

    @staticmethod
    def _form(msg: Soup.ServerMessage, prose: str = "") -> dict[str, str]:
        """The fields of a posted form; `_BadForm` for anything else. The field
        *prose* may be as long as the body: whoever reads it says so on the page
        if it is too long, where a bare error would lose what was written."""
        content_type, _params = msg.get_request_headers().get_content_type()
        if (content_type or "").lower() != FORM:
            raise _BadForm
        body = msg.get_request_body().flatten().get_data() or b""
        try:
            fields = parse_qsl(body.decode("utf-8"), keep_blank_values=True, max_num_fields=FIELDS_MAX)
        except ValueError:  # UnicodeDecodeError is one
            raise _BadForm from None
        if any(len(text) > FIELD_MAX for name, value in fields if name != prose for text in (name, value)):
            raise _BadForm
        return dict(fields)

    # -- pairing, and who is paired (§3.4)

    def pair(self) -> dict | None:
        """`web.pair`'s answer: a new code, or None when nothing listens."""
        if self._serving is None:
            return None
        code = self.codes.mint()
        url = f"{self._url()}pair?code={code}"
        return {
            "code": code,
            "url": url,
            "expires": time.time() + webauth.CODE_LIFE_S,
            "qr": qrrender.matrix(url),
            "paused": self.codes.locked_for(),
        }

    def _tell(self, msgid: str, **args: str) -> None:
        try:
            self._notify(msgid, args)
        except Exception:
            log.exception("web interface: a notification could not be posted")

    def _on_locked(self, source: str) -> None:
        log.warning("web interface: pairing is paused after too many wrong codes, the last from %s", source)
        self._tell(LOCKED_MSGID, source=source)

    def _pair_page(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        """The form alone: no GET uses a code up, or says whether it is good."""
        code = webauth.shown_code(asked.query.get("code") or "")
        self._look_at_icons()  # the list is this phone's next page
        self._pair_form(msg, 200, code, "paused" if self.codes.locked() else "")

    def _pair_form(self, msg: Soup.ServerMessage, status: int, code: str = "", notice: str = "") -> None:
        page = webpages.render_pair({"code": code, "notice": notice}, self._language(msg))
        self._respond(msg, status, HTML, page)

    def _pair(self, msg: Soup.ServerMessage, _asked: _Asked) -> None:
        fields, source = self._form(msg), _peer(msg.get_remote_address())[0]
        if not self.codes.redeem(fields.get("code", ""), source):
            self._pair_form(msg, 403, notice="paused" if self.codes.locked() else "wrong")
            return
        # The code is used up by now, whatever comes of it.
        try:
            device, token = self.devices.pair(fields.get("name", ""), source)
        except webauth.TooManyDevices:
            log.warning("web interface: not paired: there are %d devices already", webauth.DEVICES_MAX)
            self._pair_form(msg, 409, notice="full")
            return
        except (OSError, ValueError) as err:
            log.warning("web interface: not paired: the device could not be saved: %s", err)
            self._pair_form(msg, 500, notice="unsaved")
            return
        log.info("web interface: paired a device from %s", source)
        self._tell(PAIRED_MSGID, source=source, name=self._device_file.read()[device]["name"])
        self._see_other(msg, "/", webauth.cookie_header(device, token, self.settings.port))

    def _own_form(self, msg: Soup.ServerMessage, asked: _Asked, prose: str = "") -> dict[str, str] | None:
        """The fields of a form that was served to the device that sends it;
        None for any other, which is refused here. Every POST of a paired
        device goes through this."""
        fields = self._form(msg, prose)
        if webauth.csrf_matches(asked.token, fields.get("csrf")):
            return fields
        self._respond(msg, 403, HTML, webpages.render_error({"status": 403}, self._language(msg)))
        return None

    def _logout(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        if self._own_form(msg, asked) is None:
            return
        cookie = webauth.cleared_cookie_header(self.settings.port)
        try:
            self.devices.revoke(asked.device)
        except OSError as err:  # it is refused from here on all the same
            log.warning("web interface: a device was unpaired, but that could not be saved: %s", err)
            msg.get_response_headers().replace("Set-Cookie", cookie)
            self._respond(msg, 500, HTML, webpages.render_unpaired({}, self._language(msg)))
            return
        log.info("web interface: a device unpaired itself")
        self._see_other(msg, "/pair", cookie)

    def revoke(self, device: str) -> int:
        """`web.revoke`: how many devices were unpaired, by id or with
        `protocol.WEB_EVERY_DEVICE` all of them. Their next request is
        `/pair`'s, whatever they have open: the cookie is asked about at every
        one. OSError when that could not be saved: they are out all the same,
        and it is tried again (`_write_device`)."""
        every = device == protocol.WEB_EVERY_DEVICE
        count = self.devices.revoke_all() if every else int(self.devices.revoke(device))
        if count:
            log.info("web interface: %d device(s) unpaired", count)
        return count

    # -- a revoke outlives the service (D64)

    def _write_device(self, device: str | None, row: dict | None) -> None:
        """Every write of the table: `DeviceFile.write`, with a timer for as
        long as a revoke is not on disk. Any write that works ends it."""
        try:
            self._device_file.write(device, row)
        finally:
            if not self._device_file.unsaved:
                self._stop_timer("_devices_source")
            elif not self._devices_source:
                self._devices_source = GLib.timeout_add_seconds(DEVICES_RETRY_S, self._retry_devices)

    def _retry_devices(self) -> bool:
        try:
            self._device_file.save()
        except OSError as err:
            log.debug("web interface: a revoke is still not saved: %s", err)
            return GLib.SOURCE_CONTINUE
        self._devices_source = 0
        log.info("web interface: the revoke is saved")
        return GLib.SOURCE_REMOVE

    def _settle_devices(self) -> None:
        """At the stop: a revoke that is not on disk is written, or the file
        goes, so that the next service lets no revoked phone back in."""
        self._stop_timer("_devices_source")
        if not self._device_file.unsaved:
            return
        try:
            self._device_file.save()
            return
        except OSError as err:
            why = err
        try:
            self._device_file.discard()
        except OSError as err:
            log.error(
                "web interface: a revoke could not be saved (%s), nor the list of phones removed (%s): "
                "the next service lets the revoked phone in until it is revoked again", why, err,
            )  # fmt: skip
        else:
            log.warning(
                "web interface: a revoke could not be saved (%s): the list of phones is removed, and "
                "every phone has to be paired again", why,
            )  # fmt: skip

    # -- the lists (§3.6)

    def _remote_control_now(self) -> str:
        """`remotelink.on_at_startup`'s answer, at most a minute old."""
        now = self._clock()
        if self._remote_control is None or now - self._remote_control[0] >= REMOTE_CONTROL_S:
            self._remote_control = now, remotelink.on_at_startup()
        return self._remote_control[1]

    def _show(
        self, msg: Soup.ServerMessage, asked: _Asked, render: Callable, model: dict | None, status: int = 200
    ) -> None:
        """A page with forms of the device's own; None is nothing there."""
        if model is None:
            self._refuse(msg, 404)
            return
        page = render({**model, "csrf": webauth.csrf_for(asked.token)}, self._language(msg))
        self._respond(msg, status, HTML, page)

    def _with_icons(self, groups: list[dict]) -> list[dict]:
        """Each of *groups* with its `icon`: the version of its project icon as
        held, "" for none. Their folders are looked at again, for the next page."""
        self.icons.look(group["folder"] for group in groups)
        for group in groups:
            icon = self.icons.held(group["folder"]) if group["folder"] else None
            group["icon"] = icon.version if icon else ""
        return groups

    def _look_at_icons(self) -> None:
        """Read the icons of the projects listed, ahead of the page that shows
        them. Never raises."""
        try:
            feed = self._feed()
            self.icons.look(weblists.folder(feed, key, sessions) for key, sessions in weblists.groups(feed))
        except Exception:
            log.exception("web interface: the project icons were not looked at")

    def _project_icon(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        """A project's icon, as the pages name it: kept by the browser when
        asked for by the version there is, since another has another address."""
        feed, key = self._feed(), ("proj", asked.name)
        sessions = dict(weblists.groups(feed)).get(key)
        root = weblists.folder(feed, key, sessions) if sessions is not None else ""
        icon = self.icons.held(root) if root else None
        if icon is None:
            self._refuse(msg, 404)
            return
        kept = asked.query.get("v") == icon.version
        self._respond(msg, 200, "image/svg+xml", icon.data, ICON_HEADERS_KEPT if kept else ICON_HEADERS)

    def _home(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        groups = self._with_icons(weblists.home(self._feed()))
        model = {"groups": groups, "remote_control": self._remote_control_now()}
        self._show(msg, asked, webpages.render_home, model)

    def _group(
        self, msg: Soup.ServerMessage, asked: _Asked, key: tuple, form: dict | None = None, status: int = 200
    ) -> None:
        """A group's page; *form* is its form come back, with what is wrong.
        The address can name a draft for the form to hold. While any of
        the group's sessions runs, a button that asks for it (`new`) is in its place."""
        model = weblists.group(self._feed(), key, asked.query.get("page") or "", self.links)
        if model is not None:
            self._with_icons([model])
            draft = asked.query.get("draft") or ""
            if form is None and (draft or asked.query.get("new") or not model["running"]):
                form = self.launcher.form(key, draft=draft)
            model["form"], model["drafts"] = form, []
            if key != FAV_GROUP:
                drafts = self.launcher.drafts.of(key)
                model["drafts"] = [{"id": id_, "text": record["text"]} for id_, record in drafts.items()]
            model["kept"] = asked.query.get("kept") or ""
        self._show(msg, asked, webpages.render_group, model, status)

    def _session_of(self, asked: _Asked) -> dict | None:
        if not SESSION_ID.fullmatch(asked.name):
            return None
        return weblists.session(self._feed(), asked.name, self.links)

    def _session(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        self._show(msg, asked, webpages.render_session, self._session_of(asked))

    def _opened(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        """The page's script says that a session's link to Claude was followed,
        which leads away from here: the session is read (`ServiceCore.session_opened`)."""
        if self._own_form(msg, asked) is None:
            return
        if self._session_of(asked) is None:
            self._refuse(msg, 404)
            return
        self._core.session_opened(asked.name)
        self._respond(msg, 200, JSON, "{}")

    # -- a session's attachments

    def _later(self, msg: Soup.ServerMessage, path: str, work: Callable, land: Callable[[Any], None]) -> None:
        """Answer *msg* with *land*, on the main loop, of what *work* returns on a
        thread. The thread may outlast the connection (a folder on a mount that
        hangs), so there are `ATTACHMENTS_MAX` at most."""
        if self._reading >= ATTACHMENTS_MAX:
            self._refuse(msg, 429)
            return
        began = self._clock()

        def caught() -> Any:
            try:
                return work()
            except Exception:
                log.exception("web interface: the attachments could not be read")
                return None

        def landed(result: Any) -> None:
            self._reading -= 1
            try:
                if result is None:
                    self._refuse(msg, 500)
                else:
                    land(result)
            except Exception:
                log.exception("web interface: a request failed")
                self._refuse(msg, 500)
            finally:
                msg.unpause()
            self._log_request(msg, path, began)

        self._reading += 1
        msg.pause()
        self._run(caught, landed)

    def _attachments_of(self, asked: _Asked) -> tuple[webattachments.Source, str] | None:
        """Those of the session *asked* names, and its title; None for one that
        is not listed."""
        model = self._session_of(asked)
        if model is None:
            return None
        source = webattachments.gather(self._core, self._feed().store.get_session(asked.name))
        return source, model["session"]["title"]

    def _attachments(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        found = self._attachments_of(asked)
        if found is None:
            self._refuse(msg, 404)
            return
        source, title = found

        def land(rows: list[dict]) -> None:
            model = {"id": asked.name, "title": title, "attachments": rows}
            self._show(msg, asked, webpages.render_attachments, model)

        path = f"/s/{asked.name}/attachments"
        self._later(msg, path, lambda: webattachments.listed(source, self._transcripts), land)

    def _attachment(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        """An attachment itself. It is a file an agent wrote, so its headers are
        `webattachments`' and not a page's."""
        found = self._attachments_of(asked)
        if found is None:
            self._refuse(msg, 404)
            return
        # A connection carries one response, so a closed one holds nothing.
        held = sum(one.held for one in self._connections if not one.conn.is_closed())
        if held + self._reading * webattachments.SIZE_MAX >= ATTACHMENTS_HELD_MAX:
            self._refuse(msg, 429)
            return
        source, _title = found
        download = bool(asked.query.get("download"))
        span = msg.get_request_headers().get_list("Range")

        def land(served: webattachments.Served) -> None:
            if served.status not in (200, 206, 416):
                self._refuse(msg, served.status)
                return
            self._carries(msg, len(served.data))
            content_type = served.content_type or webattachments.OCTETS
            self._respond(msg, served.status, content_type, served.data, served.headers)

        def work() -> webattachments.Served:
            return webattachments.serve(source, self._transcripts, asked.ref, download, span)

        self._later(msg, f"/s/{asked.name}/attachments/{asked.ref}", work, land)

    def _carries(self, msg: Soup.ServerMessage, held: int) -> None:
        """The connection of *msg* is sent an attachment of *held* bytes."""
        conn = self._connection_of(msg)
        self._connections = [
            replace(one, total=ATTACHMENT_TOTAL_S, held=held) if one.conn is conn else one
            for one in self._connections
        ]

    # -- what a phone starts (§3.8, §3.9)

    def _new_session(self, msg: Soup.ServerMessage, asked: _Asked, key: tuple) -> None:
        fields = self._own_form(msg, asked, prose="prompt")
        if fields is None or self._unlisted(msg, asked, key, fields):
            return
        launch, form = self.launcher.start(key, asked.device, fields)
        if launch:
            self._see_other(msg, f"/launch/{launch}")
        else:
            self._group(msg, asked, key, form, 422)

    def _unlisted(self, msg: Soup.ServerMessage, asked: _Asked, key: tuple, fields: dict[str, str]) -> bool:
        """Whether the group a form is for has left the list since its page was
        loaded: archived, say. The prompt may be on no other page."""
        if weblists.listed(self._feed(), key):
            return False
        prompt = fields.get("prompt", "").strip()
        self._show(msg, asked, webpages.render_unsent, {"prompt": prompt} if prompt else None, 404)
        return True

    # -- drafts (§3.8a)

    @staticmethod
    def _group_in(said: dict) -> tuple[str, str]:
        """The group that a form, an address or a script's save names."""
        name = said.get("project")
        return CHATS_GROUP if said.get("chats") else ("proj", name if isinstance(name, str) else "")

    def _save_draft(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        """A script's save, which is answered in JSON whatever comes of it."""
        headers = msg.get_request_headers()
        if not webauth.csrf_matches(asked.token, headers.get_list("X-Collins-CSRF")):
            self._respond(msg, 403, JSON, "{}")
            return
        status, answer = 200, {}
        try:
            content_type, _params = headers.get_content_type()
            sent = None
            if (content_type or "").lower() == JSON:
                try:
                    sent = json.loads(msg.get_request_body().flatten().get_data() or b"")
                except (ValueError, RecursionError):  # UnicodeDecodeError is one
                    pass
            if not isinstance(sent, dict):
                raise webdrafts.Unsaved(400, (weblaunch.UNREADABLE, {}))
            if not self.launcher.drafts.may_save(asked.device):
                raise webdrafts.Unsaved(429, (weblaunch.TOO_OFTEN, {}))
            key = self._group_in(sent)
            if not weblists.listed(self._feed(), key):
                raise webdrafts.Unsaved(400, (webpages.NOT_LISTED, {}))
            answer = self.launcher.save(key, sent, asked.device).reply()
        except webdrafts.Unsaved as err:
            status, answer = err.status, {"error": webpages.said(self._language(msg), err.notice)}
            if err.status == 409:
                answer["limit"] = True
        except Exception:
            log.exception("web interface: a draft's save failed")
            status, answer = 500, {"error": webpages.said(self._language(msg), (webdrafts.NOT_WRITTEN, {}))}
        self._respond(msg, status, JSON, json.dumps(answer))

    def _save_draft_form(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        """The same from a page with no script."""
        fields = self._own_form(msg, asked, prose="prompt")
        if fields is None:
            return
        key = self._group_in(fields)
        if self._unlisted(msg, asked, key, fields):
            return
        if not self.launcher.drafts.may_save(asked.device):
            form = self.launcher.form(key, fields, None, fields.get("draft", ""), (weblaunch.TOO_OFTEN, {}))
            self._group(msg, asked, key, form, 429)
            return
        saved, form = self.launcher.save_form(key, fields)
        if saved is None:
            self._group(msg, asked, key, form, 422)
            return
        self._see_other(msg, webpages.draft_path(key, saved.draft, saved.copied or "saved"))

    def _delete_page(
        self, msg: Soup.ServerMessage, asked: _Asked, said: dict | None = None, changed: bool = False
    ) -> None:
        """Asks first, quoting the draft as it is now. One that is gone, by its
        page's address or form *said*, is the project's page again."""
        said = asked.query if said is None else said
        record = self.launcher.drafts.get(asked.name)
        if record is None:
            key = self._group_in(said)
            self._see_other(msg, webpages.group_path(*key) if weblists.listed(self._feed(), key) else "/")
            return
        kind, name = webdrafts.group_of(record)
        model = {
            "group": {"kind": kind, "name": name},
            "id": asked.name,
            "text": record["text"],
            "base": newchat.draft_fingerprint(record),
            "changed": changed,
        }
        self._show(msg, asked, webpages.render_delete_draft, model, 409 if changed else 200)

    def _delete_draft(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        fields = self._own_form(msg, asked)
        if fields is None:
            return
        try:
            gone = self.launcher.drafts.remove(asked.name, fields.get("base", ""))
        except webdrafts.Unsaved as err:
            self._refuse(msg, err.status)
            return
        self._delete_page(msg, asked, fields, changed=not gone)

    # -- a resume, and what came of a start

    def _resume(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        if self._own_form(msg, asked) is None:
            return
        found = self._session_of(asked)
        if found is None:
            self._refuse(msg, 404)
            return
        launch = self.launcher.resume(asked.name, asked.device) if found["session"]["resumable"] else ""
        if launch is None:
            self._refuse(msg, 404)  # gone since the lists were read, as if they had not had it
            return
        self._see_other(msg, f"/launch/{launch}" if launch else f"/s/{asked.name}")

    def _launch(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        model = self.launcher.page(asked.name, asked.device, self.links)
        if model is not None:
            model["remote_control"] = self._remote_control_now()
        self._show(msg, asked, webpages.render_launch, model)

    def _project_page(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        self._show(msg, asked, webpages.render_add_project, {"path": "", "trust": False, "notice": None})

    def _add_project(self, msg: Soup.ServerMessage, asked: _Asked) -> None:
        fields = self._own_form(msg, asked)
        if fields is None:
            return
        name, wrong = self.launcher.add_project(fields)
        if wrong is None:
            self._see_other(msg, webpages.group_path("proj", name))
            return
        model = {"path": fields.get("path", ""), "trust": "trust" in fields, "notice": wrong}
        self._show(msg, asked, webpages.render_add_project, model, 422)

    # -- the certificate's pages, and the style sheet

    def _cert_page(self, msg: Soup.ServerMessage, _asked: _Asked) -> None:
        model = {"fingerprint": webcert.fingerprint(self._certificate.anchor)}
        self._respond(msg, 200, HTML, webpages.render_cert(model, self._language(msg)))

    def _cert_file(self, msg: Soup.ServerMessage, _asked: _Asked) -> None:
        msg.get_response_headers().replace("Content-Disposition", 'attachment; filename="collins.crt"')
        self._respond(msg, 200, "application/x-x509-ca-cert", self._certificate.anchor)

    def _cert_profile(self, msg: Soup.ServerMessage, _asked: _Asked) -> None:
        where = reached_at(self.settings.bind)
        profile = webcert.mobileconfig(self._certificate.anchor, socket.gethostname(), where)
        self._respond(msg, 200, "application/x-apple-aspen-config", profile)

    def _css(self, msg: Soup.ServerMessage, _asked: _Asked) -> None:
        self._respond(msg, 200, "text/css; charset=utf-8", webpages.CSS)

    def _manifest(self, msg: Soup.ServerMessage, _asked: _Asked) -> None:
        self._respond(msg, 200, "application/manifest+json", webpages.MANIFEST)

    def _icon(self, msg: Soup.ServerMessage, png: bytes) -> None:
        self._respond(msg, 200, "image/png", png)

    def _script(self, script: str, msg: Soup.ServerMessage, _asked: _Asked) -> None:
        self._respond(msg, 200, "text/javascript; charset=utf-8", script)

    # -- a response

    @staticmethod
    def _language(msg: Soup.ServerMessage) -> str:
        return webpages.language_for(msg.get_request_headers().get_list("Accept-Language"))

    @staticmethod
    def _dress(msg: Soup.ServerMessage) -> None:
        """The headers of every response, whatever its status."""
        headers = msg.get_response_headers()
        for name, value in HEADERS.items():
            headers.replace(name, value)

    def _respond(
        self,
        msg: Soup.ServerMessage,
        status: int,
        content_type: str,
        body: str | bytes,
        headers: dict[str, str] | None = None,
    ) -> None:
        """*headers* are said over `HEADERS`, for what is no page of ours."""
        self._dress(msg)
        for name, value in (headers or {}).items():
            msg.get_response_headers().replace(name, value)
        msg.set_status(status, None)
        data = body.encode("utf-8") if isinstance(body, str) else body
        msg.set_response(content_type, Soup.MemoryUse.COPY, data)

    def _see_other(self, msg: Soup.ServerMessage, where: str, cookie: str = "") -> None:
        """On to the page *where*, asked for with a GET."""
        self._dress(msg)
        headers = msg.get_response_headers()
        headers.replace("Location", where)
        if cookie:
            headers.replace("Set-Cookie", cookie)
        msg.set_status(303, None)

    def _refuse(self, msg: Soup.ServerMessage, status: int, allow: str = "GET, POST") -> None:
        """An error: with a page, but for a source, a name or an origin that is
        not ours to talk to, which gets the number alone. Never raises."""
        try:
            if status in (403, 421):
                self._dress(msg)
                msg.set_status(status, None)
                return
            if status == 405:
                msg.get_response_headers().replace("Allow", allow)
            self._respond(msg, status, HTML, webpages.render_error({"status": status}, self._language(msg)))
        except Exception:
            log.exception("web interface: an error page failed")
            msg.set_status(500, None)

    def _log_request(self, msg: Soup.ServerMessage, path: str, began: float) -> None:
        """The path alone: never the query, the `Referer` (`/pair?code=…` is
        one), a cookie or a field."""
        if not log.isEnabledFor(logging.DEBUG):
            return
        peer = _peer(msg.get_remote_address())
        ms = (self._clock() - began) * 1000
        what = msg.get_method()[:20], (path or "")[:200]
        log.debug("web: %r %r %d %d ms %s", *what, msg.get_status(), ms, peer and peer[0])

    # -- what it says of itself

    def _url(self) -> str:
        """The address to open; "" while nothing listens."""
        if self._serving is None:
            return ""
        bind, port = self._serving
        return url_for(reached_at(bind), port)

    def status(self) -> dict:
        """`web.status`'s answer. `cert_replaced` is there only for a
        certificate that took another's place: when it did, or 0 where that is
        not known."""
        settings = self.settings
        problem, detail = self._failure
        if settings.enabled and not problem:
            if settings.networks is None:
                problem = PROBLEM_SOURCES
            elif not settings.networks:
                problem = PROBLEM_NO_SOURCES
            elif self._not_renewed[0]:
                problem, detail = self._not_renewed
            elif self._nonlocal_bind:
                problem = PROBLEM_NONLOCAL_BIND
            elif missing := self._missing_address():
                problem, detail = PROBLEM_CERT_ADDRESS, missing
        status = {
            "enabled": settings.enabled,
            "listening": self._serving is not None,
            "url": self._url(),
            "problem": problem,
            "detail": detail,
            "cert_sha256": "",
            "cert_expires": 0,
            "devices": [
                {"id": device, **{key: row[key] for key in ("name", "created", "last_seen", "source")}}
                for device, row in self._device_file.read().items()
            ],
            "devices_unsaved": self._device_file.unsaved,
        }
        if self._certificate is not None:
            result = self._certificate.result
            status["cert_sha256"] = webcert.fingerprint(self._certificate.anchor)
            status["cert_expires"] = result.not_after
            if result.replaced:
                status["cert_replaced"] = result.made_at
        return status
