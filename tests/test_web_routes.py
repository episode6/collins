# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The web interface's listener (`collins/service/web.py`) with no socket: its
two handlers on a made-up message, `_admit` and the sweep on made-up
connections, the settings on a worker the test runs itself. The same rules on
real connections are scripts/check_web_listener.py's."""

import importlib.util
import ipaddress
import json
import logging
import re
import struct
import types
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

import gi
import pytest
from test_weblaunch import LaunchCore

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup  # noqa: E402

from collins import chats, i18n, newchat, remotelink, trust, webauth, webcert, webpages  # noqa: E402
from collins.service import web, webdrafts, weblists  # noqa: E402

# What a browser sends is said once, for these and for the checks.
_SPEC = importlib.util.spec_from_file_location(
    "web_client", Path(__file__).resolve().parent.parent / "scripts" / "web_client.py"
)
web_client = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(web_client)

PHONE = "192.168.1.21"
BIND = "192.168.1.20"
HOST = f"{BIND}:7443"
DER = b"not really a certificate"

SETTINGS = {
    "web_enabled": True,
    "web_bind": BIND,
    "web_port": 7443,
    "web_allowed_sources": "192.168.1.0/24",
    "web_names": "",
}


def _address(text, port=50000):
    return Gio.InetSocketAddress.new_from_string(text, port)


class Message:
    """A `Soup.ServerMessage` as far as the handlers use one, its headers and
    its body libsoup's own."""

    def __init__(
        self,
        source=PHONE,
        method="GET",
        host=HOST,
        port=50000,
        body=None,
        chunked=False,
        form=None,
        browser=True,
        page="",
        local=BIND,
        **headers,
    ):
        """What a browser sends, with *headers* over it (None leaves one out).
        *body* is a length alone, *form* the fields of a form, or its bytes."""
        self.data = b""
        if form is not None:
            method = "POST"
            self.data = form if isinstance(form, bytes) else urlencode(form).encode()
            body = len(self.data)
            headers = {"Content_Type": web.FORM, **headers}
        sent = web_client.browser_headers(method, host or HOST, page=page) if browser else {}
        sent.update({name.replace("_", "-"): value for name, value in headers.items()})
        self.remote = _address(source, port)
        self.local = _address(local, 7443)
        self.method = method
        self.request = Soup.MessageHeaders.new(Soup.MessageHeadersType.REQUEST)
        self.response = Soup.MessageHeaders.new(Soup.MessageHeadersType.RESPONSE)
        self.accumulates = True
        self.status = 0
        self.body = None
        self.handlers = {}
        if host is not None:
            self.request.append("Host", host)
        if body is not None:
            self.request.set_content_length(body)
        if chunked:
            self.request.set_encoding(Soup.Encoding.CHUNKED)
        for name, value in sent.items():
            if value is not None:
                self.request.append(name, value)

    def get_remote_address(self):
        return self.remote

    def get_local_address(self):
        return self.local

    def get_method(self):
        return self.method

    def get_request_headers(self):
        return self.request

    def get_response_headers(self):
        return self.response

    def get_request_body(self):
        return types.SimpleNamespace(
            set_accumulate=lambda on: setattr(self, "accumulates", on),
            flatten=lambda: GLib.Bytes.new(self.data if self.accumulates else b""),
        )

    def connect(self, signal, handler):
        self.handlers[signal] = handler

    paused = False

    def pause(self):
        self.paused = True

    def unpause(self):
        assert self.paused
        self.paused = False

    def set_status(self, status, _phrase):
        self.status = status

    def get_status(self):
        return self.status

    def set_response(self, content_type, _use, data):
        self.response.replace("Content-Type", content_type)
        self.body = data

    def chunk(self, size):
        self.handlers["got-chunk"](self, GLib.Bytes.new(b"x" * size))

    @property
    def text(self):
        return (self.body or b"").decode()


class Connection:
    """A `Gio.SocketConnection` that knows whether it is closed."""

    def __init__(self, source=PHONE, port=50000):
        self.remote = _address(source, port)
        self.closed = False

    def is_closed(self):
        return self.closed

    def close(self, _cancellable):
        self.closed = True


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Worker:
    """The certificate's thread, run when the test says."""

    def __init__(self):
        self.jobs = []

    def __call__(self, work, landed):
        self.jobs.append((work, landed))

    def land(self):
        work, landed = self.jobs.pop(0)
        landed(work())


def nobody(_address):
    return False


@pytest.fixture
def make(tmp_path, monkeypatch):
    """A `WebFront` that listens as far as it knows: `serve=False` leaves the
    settings to the test. The listener's own half is a stub."""
    fronts = []
    # No socket: what `_listen` has to do is noted.
    listened = []

    def listen(self):
        if self._service is None:
            listened.append((str(self.settings.bind), self.settings.port))
            self._service = types.SimpleNamespace(stop=lambda: None, close=lambda: None)
            self._serving = (self.settings.bind, self.settings.port)

    monkeypatch.setattr(web.WebFront, "_listen", listen)

    def build(*, serve=True, own=nobody, feed=None, core=None, **settings):
        kept = {**SETTINGS, **settings}
        told = []
        front = web.WebFront(
            tmp_path / "web",
            kept.get,
            own=own,
            run=Worker(),
            clock=Clock(),
            notify=lambda msgid, args: told.append(i18n.english(msgid, args)),
            feed=lambda: feed,
            core=core,
        )
        (tmp_path / "web").mkdir(exist_ok=True)  # the certificate's own doing
        front.kept, front.listened, front.told = kept, listened, told
        front._obtain = lambda asked, renew=False: web.Certificate(
            webcert.Result(
                ok=True,
                sha256="ab" * 32,
                not_after=2_000_000_000,
                made_at=1_700_000_000,
                sans=tuple(webcert.wanted_sans(
                    web.webauth.machine_addresses(asked.bind) if asked.bind.is_unspecified else asked.bind, ""
                )),
            ),
            asked.bind,
            object(),
            DER,
        )
        fronts.append(front)
        if serve:
            front.start()
            while front._run.jobs:
                front._run.land()
        return front

    yield build
    for front in fronts:
        front.stop()


def ask(front, path="/cert", *, known=True, query=None, **kw):
    """Send a request through both handlers as libsoup does: the second only
    when the first gave no status. It is a browser's, and comes on a connection that was accepted,
    unless *known* is False."""
    msg = Message(**kw)
    peer = web._peer(msg.remote)
    if known and not any(tracked.peer == peer for tracked in front._connections):
        conn = Connection(peer[0], peer[1])
        front._connections.append(web._Tracked(conn, peer, front._clock.now))
    front._on_started(None, msg)
    front._on_early(None, msg, path, None)
    msg.early = msg.status
    if not msg.status:
        front._on_request(None, msg, path, query)
    return msg


def pair(front, name="Phone", **kw):
    """Pair a phone: the `Cookie` header it sends from then on."""
    msg = ask(front, "/pair", form={"code": front.pair()["code"], "name": name}, page="/pair", **kw)
    assert msg.status == 303, msg.text
    return msg.response.get_one("Set-Cookie").partition(";")[0]


def csrf(cookie):
    return webauth.csrf_for(cookie.rpartition(".")[2])


# -- who is let in ---------------------------------------------------------------------


def test_the_certificate_page_is_served_to_an_allowed_source(make):
    msg = ask(make())
    assert msg.status == 200 and msg.early == 0
    assert webcert.fingerprint(DER) in msg.text
    assert 'href="/collins.crt"' in msg.text and 'href="/collins.mobileconfig"' in msg.text


@pytest.mark.parametrize(
    "kw",
    [
        {},
        {"method": "POST", "body": 10},
        {"method": "POST", "chunked": True},
        {"method": "POST", "body": 10**9},
        {"method": "DELETE"},
        {"host": "elsewhere:1"},
        {"host": None},
        {"form": {"code": "7K3M-9QXV"}},
    ],
)
def test_a_refused_source_gets_the_number_and_nothing_else(make, kw):
    front = make()
    msg = ask(front, source="192.168.2.5", **kw)
    assert msg.early == 403 and msg.body is None
    # With the cookie of a paired phone too.
    msg = ask(front, "/", source="192.168.2.5", Cookie=pair(front), **kw)
    assert msg.early == 403
    assert msg.body is None
    assert msg.response.get_one("Connection") == "close"


def test_a_source_the_machine_holds_is_let_in_by_host_and_not_by_range(make):
    def own(address):
        return str(address) == PHONE

    assert ask(make(own=own)).status == 403
    assert ask(make(own=own, web_allowed_sources=f"192.168.1.0/24 {PHONE}")).status == 200


@pytest.mark.parametrize("sources", ["", "192.168.1.0/24 nonsense", "8.8.8.0/24"])
def test_a_list_that_is_empty_or_does_not_parse_lets_nobody_in(make, sources):
    front = make(web_allowed_sources=sources)
    assert ask(front).status == 403
    assert not front._admit(_address(PHONE))
    status = front.status()
    assert status["listening"] and status["problem"] == ("sources" if sources else "no-sources")


@pytest.mark.parametrize("host", [None, "", BIND, f"{BIND}:7444", "collins.example:7443", "evil.example"])
def test_a_name_that_is_not_ours_is_misdirected(make, host):
    msg = ask(make(), host=host)
    assert msg.early == 421 and msg.body is None


def test_a_name_of_the_setting_is_ours(make):
    assert ask(make(web_names="box.lan"), host="BOX.lan:7443").status == 200


# -- what is refused before a handler --------------------------------------------------


@pytest.mark.parametrize("method", ["HEAD", "PUT", "OPTIONS", "DELETE", "BREW"])
def test_only_get_and_post(make, method):
    msg = ask(make(), method=method)
    assert msg.early == 405 and msg.response.get_one("Allow") == "GET, POST"


def test_a_body_has_to_say_how_long_it_is_and_be_short_enough(make):
    front = make()
    assert ask(front, method="POST").early == 411
    assert ask(front, method="POST", chunked=True).early == 411
    assert ask(front, method="POST", body=web.BODY_MAX + 1).early == 413
    assert ask(front, method="POST", body=2**62).early == 413
    assert ask(front, method="POST", body=web.BODY_MAX).early == 0


def test_twenty_requests_a_second_for_each_source(make):
    front = make()
    assert [ask(front).status for _ in range(20)] == [200] * 20
    assert ask(front).early == 429
    assert ask(front, source="192.168.1.22").status == 200
    front._clock.now += 1
    assert ask(front).status == 200


def test_a_source_with_no_right_to_ask_spends_nothing(make):
    front = make()
    for _ in range(50):
        assert ask(front, host="elsewhere").early == 421
    assert ask(front).status == 200


# -- the body (D39) ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, kw",
    [
        (403, {"source": "192.168.2.5", "method": "POST", "body": 10}),
        (405, {"method": "PUT", "body": 10}),
        (411, {"method": "POST", "chunked": True}),
        (413, {"method": "POST", "body": web.BODY_MAX + 1}),
        (421, {"host": "elsewhere", "method": "POST", "body": 10}),
        (0, {"method": "GET", "body": 10}),
        (0, {"method": "GET"}),
    ],
)
def test_only_an_accepted_post_has_its_body_kept(make, status, kw):
    msg = ask(make(), **kw)
    assert msg.early == status and msg.accumulates is False


def test_a_post_over_the_rate_has_its_body_dropped_too(make):
    front = make()
    for _ in range(20):
        assert ask(front, method="POST", body=10).accumulates is True
    late = ask(front, method="POST", body=10)
    assert late.early == 429 and late.accumulates is False


@pytest.mark.parametrize(
    "kw", [{"method": "POST", "body": 10}, {"method": "PUT"}, {"source": "192.168.2.5"}, {}]
)
def test_a_connection_is_closed_past_the_bound_and_not_at_it(make, kw):
    front = make()
    source = kw.get("source", PHONE)
    mine, other = Connection(source, 50001), Connection(source, 50002)
    for conn in (other, mine):
        front._connections.append(web._Tracked(conn, web._peer(conn.remote), 0))
    msg = ask(front, port=50001, **kw)
    msg.chunk(web.BODY_MAX // 2)
    msg.chunk(web.BODY_MAX // 2)
    assert not mine.closed
    msg.chunk(1)
    assert mine.closed and not other.closed
    msg.chunk(100)  # what was read already may still come


@pytest.mark.parametrize(
    "status, kw", [(500, {"method": "POST", "body": 10}), (500, {}), (403, {"source": "192.168.2.5"})]
)
def test_a_request_whose_connection_is_not_known_is_refused(make, caplog, status, kw):
    """Nothing could be closed past the bound, so it fails closed."""
    front = make()
    other = Connection(PHONE, 50002)
    front._connections.append(web._Tracked(other, web._peer(other.remote), front._clock.now))
    msg = ask(front, known=False, **kw)
    assert msg.early == status and msg.accumulates is False
    assert (msg.body is None) == (status == 403)
    assert "connection is not known" in caplog.text
    assert not other.closed


# -- the headers of every response --------------------------------------------------------


@pytest.mark.parametrize(
    "path, kw",
    [
        ("/cert", {}),
        ("/", {}),
        ("/collins.crt", {}),
        ("/collins.mobileconfig", {}),
        ("/static/app.css", {}),
        ("/static/none.js", {}),
        ("/pair", {}),
        ("/pair", {"form": {"code": "wrong"}}),
        ("/pair", {"form": b"\xff"}),
        ("/logout", {"form": {}}),
        ("/cert", {"form": {}, "Origin": "null"}),
        ("/cert", {"method": "POST", "body": 1}),
        ("/cert", {"method": "POST"}),
        ("/cert", {"method": "PUT"}),
        ("/cert", {"method": "POST", "body": 10**9}),
        ("/cert", {"host": "x"}),
        ("/cert", {"source": "10.0.0.1"}),
    ],
)
def test_every_response_has_the_headers(make, path, kw):
    msg = ask(make(), path, **kw)
    assert msg.status
    for name, value in web.HEADERS.items():
        assert msg.response.get_list(name) == value, name
    assert "unsafe" not in web.HEADERS["Content-Security-Policy"]


def test_a_failure_is_a_page_and_is_logged(make, monkeypatch, caplog):
    front = make()
    monkeypatch.setattr(web.webpages, "render_cert", lambda *_a: 1 / 0)
    msg = ask(front)
    assert msg.status == 500 and "ZeroDivisionError" in caplog.text
    assert "ZeroDivisionError" not in msg.text and "Something went wrong" in msg.text
    assert msg.response.get_one("Cache-Control") == "no-store"


def test_a_request_that_no_handler_sees_is_bounded_too(make):
    """What libsoup answers alone, as it does for a query that is no UTF-8."""
    front = make()
    conn, msg = Connection(), Message(method="POST", body=10**9)
    front._connections.append(web._Tracked(conn, web._peer(msg.remote), 0))
    front._on_started(None, msg)
    assert msg.accumulates is False and msg.response.get_one("X-Frame-Options") == "DENY"
    msg.chunk(web.BODY_MAX)
    assert not conn.closed
    msg.chunk(1)
    assert conn.closed


@pytest.mark.parametrize("breaks", ["_dress", "_bound_body"])
def test_a_request_that_cannot_be_put_under_the_rules_is_closed(make, monkeypatch, breaks):
    front = make()
    conn, msg = Connection(), Message(method="POST", body=10)
    front._connections.append(web._Tracked(conn, web._peer(msg.remote), 0))
    monkeypatch.setattr(front, breaks, lambda _msg: 1 / 0)
    front._on_started(None, msg)
    assert conn.closed
    if breaks == "_dress":  # which comes second
        assert msg.accumulates is False


def test_a_request_that_cannot_be_judged_is_not_served(make, monkeypatch):
    front = make()
    monkeypatch.setattr(web.webauth, "source_allowed", lambda *_a: 1 / 0)
    msg = ask(front)
    assert msg.early == 500 and msg.accumulates is False


# -- the routes -----------------------------------------------------------------------------


def test_the_files(make):
    front = make()
    crt = ask(front, "/collins.crt")
    assert crt.body == DER and crt.response.get_one("Content-Type") == "application/x-x509-ca-cert"
    profile = ask(front, "/collins.mobileconfig")
    assert profile.response.get_one("Content-Type") == "application/x-apple-aspen-config"
    assert b"com.apple.security.root" in profile.body and BIND.encode() in profile.body
    css = ask(front, "/static/app.css")
    assert css.text == webpages.CSS and css.response.get_one("Content-Type").startswith("text/css")


@pytest.mark.parametrize("rel", ["icon", "apple-touch-icon"])
def test_a_home_screen_gets_its_icon(make, rel):
    front = make()
    link = re.search(rf'<link rel="{rel}" [^>]*sizes="(\d+)x\1" href="([^"]+)">', ask(front, "/pair").text)
    icon = ask(front, link[2])
    assert icon.status == 200 and icon.response.get_one("Content-Type") == "image/png"
    assert icon.body.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", icon.body[16:24]) == (int(link[1]),) * 2


def test_an_installed_page_opens_in_its_own_window(make):
    front = make()
    link = re.search(r'<link rel="manifest" href="([^"]+)">', ask(front, "/pair").text)
    msg = ask(front, link[1])
    assert msg.response.get_one("Content-Type") == "application/manifest+json"
    assert "manifest-src 'self'" in msg.response.get_one("Content-Security-Policy")
    manifest = json.loads(msg.text)
    assert (manifest["name"], manifest["start_url"], manifest["display"]) == ("Collins", "/", "standalone")
    for icon in manifest["icons"]:
        png = ask(front, icon["src"]).body
        assert "{}x{}".format(*struct.unpack(">II", png[16:24])) == icon["sizes"]


PUBLIC = [
    "/cert",
    "/collins.crt",
    "/collins.mobileconfig",
    "/static/app.css",
    "/static/icon-192.png",
    "/static/icon-512.png",
    "/static/icon-maskable-512.png",
    "/static/app.webmanifest",
    "/static/apple-touch-icon.png",
    "/pair",
]


@pytest.mark.parametrize("path", PUBLIC)
def test_what_needs_no_pairing(make, path):
    assert ask(make(), path).status == 200


@pytest.mark.parametrize(
    "path",
    ["/", "/logout", "/p/thing", "/s/1", "/cert/", "/pair/", "/cert.key", "/devices.json", "/static/x.js"],
)
def test_everything_else_does(make, path):
    """And whether it exists is not said."""
    front = make()
    for kw in ({}, {"form": {"csrf": "0" * 32}}, {"Cookie": "a=b"}):
        msg = ask(front, path, **kw)
        assert (msg.status, msg.response.get_one("Location"), msg.body) == (303, "/pair", None)
        assert msg.response.get_one("Set-Cookie") is None


def test_every_route_asks_for_what_it_should(make):
    """A new one is to be put on the right side on purpose."""
    front = make()
    assert set(front._public) == set(PUBLIC)
    cookie = pair(front)
    for path, methods in front._paired.items():
        assert ask(front, path).status == 303
        front._clock.now += 1
        if "POST" in methods:
            for form in ({}, {"csrf": ""}, {"csrf": "0" * 32}, {"csrf": "é"}):
                msg = ask(front, path, form=form, Cookie=cookie)
                assert msg.status == 403 and ("out of date" in msg.text or path == "/drafts/save")


# -- the lists (§3.6) ---------------------------------------------------------------------------


@pytest.fixture
def lists(make, app_state, tmp_path, monkeypatch):
    """A listener over a real store, with a paired phone: `get(path)` and
    `post(path)` ask as it does. Its sessions are `stage`d as (name, cwd), and
    `core` starts none of them for real."""
    from collins.sessions import Session

    monkeypatch.setattr(trust, "is_trusted", lambda _cwd: True)
    monkeypatch.setattr(trust, "trust_dir", lambda _cwd: True)
    monkeypatch.setattr(chats, "CHATS_DIR", tmp_path / "chats")
    core = LaunchCore(app_state)
    feed, running = core.feed, core.ids
    front = make(feed=feed, core=core)
    front.launcher._run = lambda _work: None  # asks nobody for models
    cookie = pair(front)

    def stage(*rows):
        found = []
        for index, (name, cwd) in enumerate(rows):
            session_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{index}"))
            path = tmp_path / f"{session_id}.jsonl"
            path.write_text("{}\n")
            found.append(Session(session_id, path, cwd, name, mtime=1.0 + index, created=100.0 - index))
        feed.store._last_sessions = found
        feed.store._apply()
        return [one.session_id for one in found]

    def get(path, **kw):
        front._clock.now += 1
        path, _mark, query = path.partition("?")
        return ask(front, path, Cookie=cookie, query=dict(parse_qsl(query)) if query else None, **kw)

    def post(address, /, **fields):
        return get(address, form={"csrf": csrf(cookie), **fields})

    return types.SimpleNamespace(
        front=front, feed=feed, core=core, stage=stage, get=get, post=post, run=running.add, cookie=cookie
    )


def test_the_three_pages(lists):
    one, two = lists.stage(("first <b>", "/w/al pha"), ("second", "/w/beta"))
    home = lists.get("/")
    assert home.status == 200 and "first" not in home.text
    assert '<a class="open pic" href="/p/al%20pha">' in home.text and ">al pha</span>" in home.text
    assert 'href="/projects/new"' in home.text and lists.get("/projects/new").status == 200
    page = lists.get("/p/al%20pha")
    assert page.status == 200 and ">al pha</h1>" in page.text and "second" not in page.text
    assert f'<a class="open" href="/s/{one}">' in page.text and "first &lt;b&gt;" in page.text
    page = lists.get(f"/s/{two}")
    assert page.status == 200 and "<h1>second</h1>" in page.text and 'href="/p/beta"' in page.text
    assert lists.get("/chats").status == 200 and lists.get("/favorites").status == 404  # there are none
    lists.feed.store.set_favorites([one], True)
    assert "first &lt;b&gt;" in lists.get("/favorites").text


ICON = b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:red" width="1" height="1"/></svg>'


def test_a_projects_icon(lists, tmp_path):
    """Read on a thread, so shown by the page after; a picture of the
    repository's, served as nothing else, and the browser's to keep by its
    version."""
    for name, data in (("alpha", ICON), ("beta", b"<svg><script>1</script></svg>"), ("gamma", None)):
        (tmp_path / name).mkdir()
        if data:
            (tmp_path / name / "project-icon.svg").write_bytes(data)
    lists.stage(*((name, str(tmp_path / name)) for name in ("alpha", "beta", "gamma")))
    jobs = lists.front._run.jobs
    assert "<img" not in lists.get("/").text and len(jobs) == 1  # no file is read for a page
    assert lists.get("/p/alpha/icon").status == 404
    lists.get("/p/alpha")
    assert len(jobs) == 1  # one thread at a time, and nothing twice
    lists.front._run.land()
    [src] = re.findall(r'<img class="icon" src="([^"]*)"', lists.get("/").text)
    assert src.startswith("/p/alpha/icon?v=") and f'src="{src}"' in lists.get("/p/alpha").text
    assert "<img" not in lists.get("/p/beta").text and not jobs

    msg = lists.get(src)
    assert (msg.status, msg.body) == (200, ICON)
    assert msg.response.get_one("Content-Type") == "image/svg+xml"
    policy = msg.response.get_one("Content-Security-Policy")
    assert "sandbox" in policy and "default-src 'none'" in policy and "script" not in policy
    assert msg.response.get_one("X-Content-Type-Options") == "nosniff"
    assert "immutable" in msg.response.get_one("Cache-Control")
    for other in ("/p/alpha/icon", "/p/alpha/icon?v=0"):
        msg = lists.get(other)
        assert msg.status == 200 and msg.response.get_one("Cache-Control") == "no-store"
    for none in ("/p/beta/icon", "/p/gamma/icon", "/p/nope/icon", "/chats/icon", "/p/alpha/icon/x"):
        assert lists.get(none).status == 404
    assert ask(lists.front, "/p/alpha/icon").status == 303  # a paired phone's alone

    # Another icon is another address, once the folder is looked at again.
    (tmp_path / "alpha" / "project-icon.svg").write_bytes(ICON.replace(b"red", b"blue"))
    lists.front._clock.now += 60
    assert src in lists.get("/").text
    lists.front._run.land()
    [new] = re.findall(r'<img class="icon" src="([^"]*)"', lists.get("/").text)
    assert new != src and b"blue" in lists.get(new).body
    assert lists.get(src).response.get_one("Cache-Control") == "no-store"


@pytest.mark.parametrize(
    "path",
    ["/p/nope", "/p/", "/p", "/p/AL%20pha", "/p/al%20pha/", "/p//w/al%20pha", "/p/%2Fw%2Fal%20pha",
     "/p/%FF", "/p/*", "/p/al%20pha/new/x", "/p/al%20pha/old",
     "/p/al+pha", "/s", "/s/", "/s/*", "/s/%2A", "/x/al%20pha",
     "/p/..", "/p/%2E%2E%2Fal%20pha", "/p/al%20pha%00", "/chats/", "/chats/new/x",
     "/launch", "/launch/", "/launch/0123456789abcdef", "/launch/*",
     "/projects", "/projects/", "/projects/x"],
)  # fmt: skip
def test_what_is_no_project_of_the_store_is_not_found(lists, path):
    lists.stage(("first", "/w/al pha"))
    assert lists.get("/p/al%20pha").status == 200
    msg = lists.get(path)
    assert msg.status == 404 and "nothing at this address" in msg.text


@pytest.mark.parametrize(
    "name", ["a%2Fb", "..", "%2e", "<script>", "é", "a?b#c", "\ud800", "new", "a\\b", "100%"]
)
def test_a_name_is_looked_up_as_it_is(lists, name):
    """Whatever is in it, the address on the list is the one that answers, asked
    for as it is written. A browser takes a `.` or `..` in an address, escaped or
    not, for a step up, so a project called that opens the list of projects."""
    lists.stage(("first", f"/w/{name}"))
    href = re.search(r'href="(/p/[^"]*)"', lists.get("/").text)[1]
    assert lists.get(href).status == 200 and "first" in lists.get(href).text
    assert lists.post(f"{href}/new").status == 422  # with no prompt


@pytest.mark.parametrize("change", ["{}x", "x{}", "{}%0A", "../{}", "{}/", "", "g" * 36, "%2E" * 36])
def test_an_id_is_an_id_the_store_has(lists, monkeypatch, change):
    [one] = lists.stage(("first", "/w/alpha"))
    assert lists.get(f"/s/{one}").status == 200
    assert lists.get(f"/s/{one.upper()}").status == 404
    assert lists.get(f"/s/{uuid.uuid4()}").status == 404
    # What does not look like one is never looked for.
    monkeypatch.setattr(weblists, "session", lambda *_a: 1 / 0)
    msg = lists.get(f"/s/{change.format(one)}")
    assert msg.status == 404 and "nothing at this address" in msg.text


def attach(lists, session_id, *files, prose=""):
    """The session's transcript, as it is after SendUserFile sent *files*."""
    blocks = [{"type": "text", "text": prose}] if prose else []
    sent = {"files": [str(one) for one in files], "caption": "As <b>asked</b>"}
    blocks.append({"type": "tool_use", "name": "SendUserFile", "id": "t", "input": sent})
    record = {"type": "assistant", "cwd": "/w", "timestamp": "2026-12-01T09:00:00.000Z",
              "message": {"role": "assistant", "content": blocks}}  # fmt: skip
    lists.feed.store.get_session(session_id).jsonl_path.write_text(json.dumps(record) + "\n")


def landed(lists, path, **kw):
    msg = lists.get(path, **kw)
    assert msg.paused and msg.status == 0
    lists.front._run.land()
    assert not msg.paused and lists.front._reading == 0
    return msg


def test_a_sessions_attachments(lists, tmp_path):
    [one] = lists.stage(("first <b>", "/w/alpha"))
    path = f"/s/{one}/attachments"
    assert f'href="{path}"' in lists.get(f"/s/{one}").text
    assert "None yet" in landed(lists, path).text
    files = {"a.png": b"\x89PNG", "r.html": b"<script>1</script>", "n.log": "é".encode(), "z.zip": b"PK\0\1",
             "v.mp4": bytes(range(100)), "p.pdf": b"%PDF"}  # fmt: skip
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    attach(lists, one, *(tmp_path / name for name in files))
    page = landed(lists, path)
    assert page.status == 200 and "As &lt;b&gt;asked&lt;/b&gt;" in page.text
    assert f'href="/s/{one}"' in page.text
    rows = re.findall(r'<a class="open" href="([^"]+)"( target)?.*?class="name">([^<]+)<', page.text)
    found = {name: (href, bool(away)) for href, away, name in rows}
    assert found.keys() == files.keys() and [n for n, (_h, away) in found.items() if not away] == ["z.zip"]
    assert str(tmp_path) not in page.text

    def served(name, query="", **kw):
        return landed(lists, found[name][0].partition("?")[0] + query, **kw)

    kinds = {"a.png": "image/png", "r.html": "text/html; charset=utf-8", "n.log": "text/plain; charset=utf-8",
             "v.mp4": "video/mp4", "p.pdf": "application/pdf"}  # fmt: skip
    for name, kind in kinds.items():
        msg = served(name)
        assert (msg.status, msg.body, msg.response.get_one("Content-Type")) == (200, files[name], kind)
        assert msg.response.get_one("Content-Disposition").startswith("inline;")
        assert msg.response.get_one("X-Content-Type-Options") == "nosniff"
        assert msg.response.get_one("Cache-Control") == "no-store"
    policy = served("r.html").response.get_one("Content-Security-Policy")
    assert policy.endswith("sandbox allow-scripts") and "connect" not in policy and "'self'" not in policy
    for name, query in [("z.zip", ""), *((name, "?download=1") for name in files)]:
        msg = served(name, query)
        assert (msg.body, msg.response.get_one("Content-Type")) == (files[name], "application/octet-stream")
        assert msg.response.get_one("Content-Disposition").startswith(f'attachment; filename="{name}"')

    msg = served("v.mp4", Range="bytes=10-19")
    assert (msg.status, msg.body) == (206, bytes(range(10, 20)))
    assert msg.response.get_one("Content-Range") == "bytes 10-19/100"
    msg = served("v.mp4", Range="bytes=100-")
    assert msg.status == 416 and msg.response.get_one("Content-Range") == "bytes */100"

    href = found["a.png"][0]
    assert ask(lists.front, href).status == 303  # a paired phone's alone
    [other] = [i for i in lists.stage(("first", "/w/alpha"), ("second", "/w/alpha")) if i != one]
    assert landed(lists, href.replace(one, other)).status == 404  # its own session's alone
    for none in ("/", "/*", "/a.png", f"/{'0' * 32}/x"):
        assert lists.get(path + none).status == 404
    assert lists.get(f"/s/{uuid.uuid4()}/attachments").status == 404
    assert landed(lists, f"{path}/{'0' * 32}").status == 404


def test_the_attachments_hold_up_no_more_than_their_threads(lists, monkeypatch):
    [one] = lists.stage(("first", "/w/alpha"))
    path = f"/s/{one}/attachments"
    waiting = [lists.get(path) for _ in range(web.ATTACHMENTS_MAX)]
    assert all(msg.paused for msg in waiting) and lists.get(path).status == 429
    monkeypatch.setattr(web.webattachments, "listed", lambda *_a: 1 / 0)
    while lists.front._run.jobs:
        lists.front._run.land()
    assert {msg.status for msg in waiting} == {500} and not any(msg.paused for msg in waiting)
    assert lists.front._reading == 0


def test_what_is_being_sent_is_bounded(lists, tmp_path, monkeypatch):
    """libsoup keeps a body until it is sent, which may take minutes."""
    monkeypatch.setattr(web.webattachments, "SIZE_MAX", 10)
    monkeypatch.setattr(web, "ATTACHMENTS_HELD_MAX", 20)
    [one] = lists.stage(("first", "/w/alpha"))
    (tmp_path / "a.txt").write_text("x" * 10)
    attach(lists, one, tmp_path / "a.txt")
    path = f"/s/{one}/attachments/{web.webattachments.ref(str(tmp_path / 'a.txt'))}"
    assert landed(lists, path, port=50001).status == 200
    waits = lists.get(path, port=50002)
    assert waits.paused and lists.get(path, port=50003).status == 429  # one sent, one read
    lists.front._run.land()
    assert waits.status == 200 and lists.get(path, port=50003).status == 429
    next(one for one in lists.front._connections if one.peer[1] == 50001).conn.closed = True
    assert landed(lists, path, port=50003).status == 200


def test_a_connection_that_carries_an_attachment_may_last(lists, tmp_path):
    [one] = lists.stage(("first", "/w/alpha"))
    (tmp_path / "a.txt").write_text("a")
    attach(lists, one, tmp_path / "a.txt")
    front = lists.front
    front._connections.clear()
    landed(lists, f"/s/{one}/attachments/{web.webattachments.ref(str(tmp_path / 'a.txt'))}")
    [tracked] = front._connections
    front._clock.now += front.total_s + 1
    front._prune()
    assert not tracked.conn.closed
    front._clock.now += web.ATTACHMENT_TOTAL_S
    front._prune()
    assert tracked.conn.closed


def test_a_running_session_has_its_link(lists):
    one, two = lists.stage(("first", "/w/alpha"), ("second", "/w/alpha"))
    record = json.dumps({"type": "bridge-session", "bridgeSessionId": "cse_0123456789ab"}) + "\n"
    for session_id in (one, two):
        lists.feed.store.get_session(session_id).jsonl_path.write_text(record)
    lists.run(one)
    href = 'href="https://claude.ai/code/session_0123456789ab" target="_blank" rel="noopener noreferrer"'
    href += f' data-opened="/s/{one}/opened" data-csrf="{csrf(lists.cookie)}"'
    page = lists.get("/p/alpha").text
    assert page.count(href) == 1 and one + "/resume" not in page
    assert page.count(f'action="/s/{two}/resume"') == 1
    assert href in lists.get(f"/s/{one}").text
    # What runs, and a button for the form.
    assert 'href="/p/alpha?new=1"' in page and 'id="new"' not in page
    assert 'id="new"' in lists.get("/p/alpha?new=1").text
    assert 'id="new"' in lists.get("/p/alpha?draft=draft-none").text  # which says that it is gone
    refused = lists.post("/p/alpha/new")
    assert refused.status == 422 and 'id="new"' in refused.text
    assert "claude.ai" not in lists.get(f"/s/{two}").text and "claude.ai" not in lists.get("/").text


def test_a_session_opened_in_claude_is_read(lists):
    one, two = lists.stage(("first", "/w/alpha"), ("second", "/w/alpha"))
    store, seen = lists.feed.store, []
    lists.core.notifications = types.SimpleNamespace(session_seen=seen.append)
    for session_id in (one, two):
        store.set_unread(session_id, True)
    # No GET does it, nor a page of somebody else's.
    assert lists.get(f"/s/{one}/opened").status == 405
    assert lists.get(f"/s/{one}/opened", form={"csrf": "0" * 32}).status == 403
    assert lists.get(f"/s/{one}/opened", form={"csrf": csrf(lists.cookie)}, Origin="null").early == 403
    assert lists.post(f"/s/{uuid.uuid4()}/opened").status == 404 and seen == []
    assert store.get_item(one).unread
    msg = lists.post(f"/s/{one}/opened")
    assert (msg.status, msg.text) == (200, "{}")
    assert not store.get_item(one).unread and store.get_item(two).unread and seen == [one]
    assert lists.post(f"/s/{one}/opened").status == 200  # and again


def test_what_a_session_said_under_its_other_ids_is_read_too(lists):
    """A /bg fork with no row of its own: the row it came from stands for it."""
    [row] = lists.stage(("first", "/w/alpha"))
    stub, seen = str(uuid.uuid4()), []
    lists.core.notifications = types.SimpleNamespace(session_seen=seen.append)
    lists.core.state.forward_session(row, stub)
    for session_id in (row, stub):
        lists.feed.store.set_unread(row, True)
        seen.clear()
        lists.core.session_opened(session_id)
        assert not lists.feed.store.get_item(row).unread and set(seen) == {row, stub}


def test_a_post_that_starts_something_is_from_a_page_of_ours(lists):
    [one] = lists.stage(("first", "/w/al pha"))
    for path in ("/p/al%20pha/new", "/chats/new", f"/s/{one}/resume", "/projects/new"):
        if path != "/projects/new":
            got = lists.get(path)
            assert got.status == 405 and got.response.get_one("Allow") == "POST"
        good = {"csrf": csrf(lists.cookie), "prompt": "x", "path": "/tmp"}
        for headers in ({"Origin": None}, {"Origin": "null"}, {"Sec_Fetch_Site": "cross-site"}):
            msg = lists.get(path, form=good, **headers)
            assert msg.early == 403 and msg.body is None
        assert lists.get(path, form={**good, "csrf": "0" * 32}).status == 403
    for path in ("/favorites/new", "/p/nope/new", f"/s/{uuid.uuid4()}/resume", "/s/x/resume", "/p/%FF/new"):
        assert lists.post(path).status == 404
    assert lists.core.asked == [] and not chats.CHATS_DIR.exists()


def location(msg):
    assert msg.status == 303, msg.text
    return msg.response.get_one("Location")


def test_a_session_is_started_and_looked_at(lists, tmp_path):
    work = tmp_path / "al pha"
    work.mkdir()
    lists.stage(("first", str(work)))
    form = re.search(r'name="once" value="(\w+)"', lists.get("/p/al%20pha").text)[1]
    sent = {"prompt": "do\r\nit", "once": form, "model": "", "effort": "", "boxes": ""}
    launch = location(lists.post("/p/al%20pha/new", **sent))
    assert re.fullmatch(r"/launch/[0-9a-f]{16}", launch)
    [spawn] = lists.core.asked
    assert spawn["cwd"] == str(work)
    page = lists.get(launch)
    assert page.status == 200 and "Starting…" in page.text and 'content="2"' in page.text
    assert "script" not in page.response.get_one("Content-Security-Policy").replace("script-src 'self'", "")
    # A second tap, and the page loaded again: that same one.
    assert location(lists.post("/p/al%20pha/new", **sent)) == launch and lists.get(launch).status == 200
    assert len(lists.core.asked) == 1 and len(lists.front.launcher._launches) == 1
    # Another phone has no such launch.
    lists.front._clock.now += 1
    assert ask(lists.front, launch, Cookie=pair(lists.front, "Tablet")).status == 404


def test_the_longest_prompt_fits_in_any_script(lists, tmp_path):
    lists.stage(("first", str(tmp_path)))
    prompt = "\U00020000" * web.FIELD_MAX
    body = urlencode({"csrf": csrf(lists.cookie), "prompt": prompt, "boxes": ""})
    assert 384 * 1024 <= len(body) <= web.BODY_MAX
    location(lists.post(webpages.group_path("proj", tmp_path.name) + "/new", prompt=prompt, boxes=""))
    session = lists.core.last()
    session.box = True
    lists.core.clock.advance(2000)
    assert session.typed == [prompt]


def test_a_prompt_that_is_refused_is_on_the_page_that_says_so(lists, tmp_path):
    lists.stage(("first", str(tmp_path)))
    here = webpages.group_path("proj", tmp_path.name)
    msg = lists.post(f"{here}/new", prompt="my <words>", effort="extreme")
    assert msg.status == 422 and "my &lt;words&gt;</textarea>" in msg.text and 'class="notice"' in msg.text
    # One too long for a session, which is more than any other field may have.
    msg = lists.post(f"{here}/new", prompt="w" * 40_000)
    assert msg.status == 422 and "w" * 40_000 in msg.text and "40000 characters" in msg.text
    assert lists.post(f"{here}/new", prompt="x", effort="e" * 40_000).status == 400
    # A project that has left the list meanwhile.
    msg = lists.post("/p/gone/new", prompt="my <words>")
    assert msg.status == 404 and "my &lt;words&gt;" in msg.text
    assert lists.core.asked == []


# -- drafts (§3.8a) -------------------------------------------------------------------------


@pytest.fixture
def alpha(lists, tmp_path):
    """A project of `lists`, its address, and `save(**fields)`: a save as the
    script of its page sends it, and `drafts()`: what is kept."""
    work = tmp_path / "alpha"
    work.mkdir()
    lists.stage(("first", str(work)))

    def save(headers=None, body=None, seq=1, **fields):
        said = {"project": "alpha", "draft": "", "base": "", "page": "ab", "seq": seq, "text": "", **fields}
        sent = json.dumps(said).encode() if body is None else body
        browser = web_client.browser_headers("POST", HOST, page="/p/alpha", fetch=True)
        ours = {"Content-Type": "application/json", "X-Collins-CSRF": csrf(lists.cookie)}
        asked = {**browser, **ours, **(headers or {})}
        return lists.get(
            "/drafts/save", form=sent, browser=False, **{k.replace("-", "_"): v for k, v in asked.items()}
        )

    lists.save, lists.work = save, str(work)
    lists.drafts = lists.core.state.get_new_chat_drafts
    return lists


def test_a_script_saves_a_draft(alpha):
    msg = alpha.save(text="Fix the <parser>\nand more", sandbox=True)
    assert msg.status == 200 and msg.response.get_one("Content-Type") == "application/json"
    assert msg.response.get_one("Cache-Control") == "no-store"
    said = json.loads(msg.text)
    [(draft, record)] = alpha.drafts().items()
    assert said == {"draft": draft, "base": newchat.draft_fingerprint(record)}
    assert (record["cwd"], record["text"]) == (alpha.work, "Fix the <parser>\nand more")
    page = alpha.get("/p/alpha")
    assert f'href="/p/alpha?draft={draft}"' in page.text and "Fix the &lt;parser&gt;</span>" in page.text
    assert f'name="draft" value="{draft}"' not in page.text
    page = alpha.get(f"/p/alpha?draft={draft}")
    assert f'name="draft" value="{draft}"' in page.text and "and more</textarea>" in page.text
    assert f'name="base" value="{said["base"]}"' in page.text
    assert "connect-src 'self'" in page.response.get_one("Content-Security-Policy")
    assert "That draft is gone" in alpha.get("/p/alpha?draft=draft-none").text
    # Written elsewhere since, it says where the text went.
    theirs = newchat.draft_record(alpha.work, "claude", "theirs", None, None, 1.0)
    alpha.core.state.set_new_chat_draft(draft, theirs)
    said = json.loads(alpha.save(text="mine", seq=2).text)
    assert said["copied"] == "changed" and said["draft"] != draft and len(alpha.drafts()) == 2
    assert json.loads(alpha.save(text="", seq=3).text) == {"draft": "", "removed": True}
    assert json.loads(alpha.save(text="late", seq=2).text)["stale"] is True and len(alpha.drafts()) == 1


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": None},
        {"Origin": "null"},
        {"Origin": "https://evil.example"},
        {"Sec-Fetch-Site": "cross-site"},
    ],
)
def test_a_save_is_from_a_page_of_ours(alpha, headers):
    msg = alpha.save(headers, text="x")
    assert msg.early == 403 and msg.body is None
    draft = {"csrf": csrf(alpha.cookie), "project": "alpha", "prompt": "x", "base": ""}
    changed = {name.replace("-", "_"): value for name, value in headers.items()}
    for path in ("/drafts/save-form", "/drafts/draft-1/delete"):
        assert alpha.get(path, form=draft, **changed).early == 403
    assert alpha.drafts() == {}


@pytest.mark.parametrize(
    "status, wrong",
    [
        (403, {"headers": {"X-Collins-CSRF": None}}),
        (403, {"headers": {"X-Collins-CSRF": "0" * 32}}),
        (400, {"headers": {"Content-Type": "text/plain"}}),
        (400, {"headers": {"Content-Type": web.FORM}}),
        (400, {"headers": {"Content-Type": None}}),
        (400, {"body": b"{"}),
        (400, {"body": b"\xff"}),
        (400, {"body": b"[" * 100_000}),
        (400, {"body": b"[]"}),
        (400, {"project": "nope"}),
        (400, {"project": 5}),
        (400, {"project": None}),
        (400, {"draft": "x"}),
        (400, {"effort": "extreme"}),
        (400, {"text": "w" * 40_000}),
    ],
)
def test_a_save_that_is_not_taken_says_so_in_json(alpha, status, wrong):
    msg = alpha.save(**{"text": "x", **wrong})
    assert msg.status == status and msg.response.get_one("Content-Type") == "application/json"
    assert (json.loads(msg.text) == {}) is (status == 403) and alpha.drafts() == {}
    if "text" in wrong:
        assert "40000 characters" in json.loads(msg.text)["error"]


def test_a_save_that_was_not_taken_can_be_sent_again_with_its_number(alpha, monkeypatch):
    """The page's script has kept none of it, so the same number says it again:
    what a page last wrote is moved by a save that was carried out alone."""
    base = json.loads(alpha.save(text="one", seq=1).text)
    said = {"draft": base["draft"], "base": base["base"], "seq": 2}

    def again(status):
        assert msg.status == status
        assert len(alpha.drafts()) == 1

    msg = alpha.save(text="w" * 40_000, **said)
    again(400)
    with monkeypatch.context() as broken:
        broken.setattr(webdrafts, "GROUP_DRAFTS_MAX", 1)
        msg = alpha.save(text="new", page="cd", seq=1)  # another page's, which there is no room for
        again(409)
    msg = alpha.save(text="", page="cd", seq=1)
    assert msg.status == 200 and "stale" not in json.loads(msg.text)
    with monkeypatch.context() as broken:
        broken.setattr(alpha.front.launcher.drafts, "may_save", lambda _device: False)
        msg = alpha.save(text="two", **said)
        again(429)
    with monkeypatch.context() as broken:
        broken.setattr(alpha.core.state, "save", lambda: 1 / 0)
        msg = alpha.save(text="two", **said)
        again(500)
    msg = alpha.save(text="two", **said)
    took = json.loads(msg.text)
    assert msg.status == 200 and "stale" not in took
    assert [record["text"] for record in alpha.drafts().values()] == ["two"]
    assert json.loads(alpha.save(text="late", **said).text)["stale"] is True  # and that one counted


def test_a_browser_that_is_paired_no_more_saves_nothing(alpha):
    alpha.front.devices.revoke(alpha.front.status()["devices"][0]["id"])
    msg = alpha.save(text="x")
    assert (msg.status, msg.response.get_one("Location")) == (303, "/pair") and alpha.drafts() == {}


def test_saves_that_come_too_often_or_are_too_many_or_break(alpha, monkeypatch):
    monkeypatch.setattr(webdrafts, "GROUP_DRAFTS_MAX", 0)
    msg = alpha.save(text="x")
    assert msg.status == 409 and json.loads(msg.text) == {
        "limit": True, "error": "Too many drafts: delete some first",
    }  # fmt: skip
    monkeypatch.undo()
    monkeypatch.setattr(alpha.core.state, "save", lambda: 1 / 0)
    msg = alpha.save(text="x")
    assert msg.status == 500 and "write it down" in json.loads(msg.text)["error"]
    monkeypatch.setattr(alpha.front.launcher, "save", lambda *_a: 1 / 0)
    assert alpha.save(text="x").status == 500
    monkeypatch.setattr(alpha.front.launcher.drafts, "may_save", lambda _device: False)
    msg = alpha.save(text="x")
    assert msg.status == 429 and "Too many requests" in json.loads(msg.text)["error"]
    msg = alpha.post("/drafts/save-form", project="alpha", prompt="my <words>")
    assert msg.status == 429 and "my &lt;words&gt;</textarea>" in msg.text
    assert "Not saved: Too many" in msg.text


def test_a_draft_with_no_script(alpha):
    to = location(alpha.post("/drafts/save-form", project="alpha", prompt="my\r\nwords"))
    [(draft, record)] = alpha.drafts().items()
    assert to == f"/p/alpha?draft={draft}&kept=saved" and record["text"] == "my\nwords"
    page = alpha.get(to)
    assert "my\nwords</textarea>" in page.text and re.search(r'id="saved"[^>]*>Saved</p>', page.text)
    said = {"project": "alpha", "draft": draft, "base": newchat.draft_fingerprint(record)}
    theirs = newchat.draft_record(alpha.work, "claude", "theirs", None, None, 1.0)
    alpha.core.state.set_new_chat_draft(draft, theirs)
    to = location(alpha.post("/drafts/save-form", **said, prompt="mine"))
    assert to.endswith("&kept=changed") and draft not in to
    assert re.search(r'id="told"[^>]*>This draft was changed somewhere else', alpha.get(to).text)
    msg = alpha.post("/drafts/save-form", project="alpha", prompt="w" * 40_000)
    assert msg.status == 422 and "w" * 40_000 in msg.text and "Not saved: " in msg.text
    # A project that has left the list meanwhile.
    msg = alpha.post("/drafts/save-form", project="gone", prompt="my <words>")
    assert msg.status == 404 and "my &lt;words&gt;" in msg.text and len(alpha.drafts()) == 2
    # Emptied, it is the plain form again.
    said = {"project": "alpha", "draft": draft, "base": newchat.draft_fingerprint(theirs)}
    assert location(alpha.post("/drafts/save-form", **said, prompt="")) == "/p/alpha"
    assert draft not in alpha.drafts()


def test_a_draft_is_deleted(alpha):
    said = json.loads(alpha.save(text="Fix it").text)
    here = f"/drafts/{said['draft']}/delete"
    page = alpha.get(f"{here}?project=alpha")
    assert page.status == 200 and "<blockquote>Fix it</blockquote>" in page.text
    alpha.save(text="Fix that", seq=2)
    msg = alpha.post(here, project="alpha", base=said["base"])
    assert msg.status == 409 and "Fix that</blockquote>" in msg.text and "changed since" in msg.text
    assert len(alpha.drafts()) == 1
    base = re.search(r'name="base" value="(\w+)"', msg.text)[1]
    assert location(alpha.post(here, project="alpha", base=base)) == "/p/alpha" and alpha.drafts() == {}
    # Gone, it is the project's page again; or home, for a project that is gone too.
    assert location(alpha.get(f"{here}?project=alpha")) == "/p/alpha"
    assert location(alpha.post(here, chats="1", base=base)) == "/chats"
    assert location(alpha.get(here)) == "/" == location(alpha.get(f"{here}?project=nope"))


def test_a_delete_that_cannot_be_written_deletes_nothing(alpha, monkeypatch):
    said = json.loads(alpha.save(text="Fix it").text)
    monkeypatch.setattr(alpha.core.state, "save", lambda: 1 / 0)
    assert alpha.post(f"/drafts/{said['draft']}/delete", base=said["base"]).status == 500
    assert len(alpha.drafts()) == 1


def test_a_draft_is_started(alpha):
    said = json.loads(alpha.save(text="Fix it").text)
    fields = {"prompt": "Fix it", "draft": said["draft"], "base": said["base"], "boxes": ""}
    msg = alpha.post("/p/alpha/new", **{**fields, "effort": "extreme"})
    assert msg.status == 422 and f'name="draft" value="{said["draft"]}"' in msg.text
    base = re.search(r'name="base" value="(\w+)"', msg.text)[1]
    location(alpha.post("/p/alpha/new", **{**fields, "base": base}))
    assert alpha.drafts() == {} and len(alpha.core.asked) == 1
    # Another page of it, which does not know.
    msg = alpha.post("/p/alpha/new", **{**fields, "once": "cd"})
    assert msg.status == 422 and "started or deleted somewhere else" in msg.text
    assert [record["text"] for record in alpha.drafts().values()] == ["Fix it"] and len(alpha.core.asked) == 1


def test_a_chats_draft_is_with_the_chats(alpha):
    said = json.loads(alpha.save(project=None, chats=True, text="hello").text)
    assert f"/chats?draft={said['draft']}" in alpha.get("/chats").text
    assert said["draft"] not in alpha.get("/p/alpha").text
    assert "hello</textarea>" in alpha.get(f"/chats?draft={said['draft']}").text
    assert "That draft is gone" in alpha.get(f"/p/alpha?draft={said['draft']}").text


def test_a_chat_is_started(lists):
    assert "New chat" in lists.get("/chats").text
    launch = location(lists.post("/chats/new", prompt="hello"))
    assert 'href="/chats"' in lists.get(launch).text
    assert lists.core.asked[0]["cwd"].startswith(str(chats.CHATS_DIR))


def test_a_session_is_resumed(lists):
    one, two = lists.stage(("first", "/w/alpha"), ("second", "/w/alpha"))
    launch = location(lists.post(f"/s/{one}/resume"))
    assert launch.startswith("/launch/") and "Starting…" in lists.get(launch).text
    lists.run(one)
    assert "Waiting for Remote Control" in lists.get(launch).text
    assert location(lists.post(f"/s/{one}/resume")) == f"/s/{one}" and len(lists.core.asked) == 1
    lists.core.refusal = {"code": "refused", "msgid": "no {what}", "args": {"what": "pty"}}
    assert "no pty" in lists.get(location(lists.post(f"/s/{two}/resume"))).text


def test_a_session_gone_since_the_lists_were_read_is_not_found(lists, monkeypatch):
    [one] = lists.stage(("first", "/w/alpha"))
    monkeypatch.setattr(lists.core, "resume_request", lambda _session_id: None)
    assert lists.post(f"/s/{one}/resume").status == lists.post(f"/s/{uuid.uuid4()}/resume").status == 404
    assert lists.core.asked == []


def test_a_project_is_added(lists, tmp_path):
    thing = tmp_path / "a thing"
    thing.mkdir()
    msg = lists.post("/projects/new", path=" thing<", trust="1")
    assert msg.status == 422 and 'value=" thing&lt;"' in msg.text and " checked>" in msg.text
    assert location(lists.post("/projects/new", path=str(thing))) == "/p/a%20thing"
    assert lists.get("/p/a%20thing").status == 200
    assert location(lists.post("/projects/new", path=str(thing))) == "/p/a%20thing"  # and again


@pytest.mark.parametrize(
    "name, script", [("newsession", webpages.NEW_SESSION_JS), ("opened", webpages.OPENED_JS)]
)
def test_a_script_is_a_file_of_ours(lists, name, script):
    msg = lists.get(f"/static/{name}.js")
    assert msg.status == 200 and msg.text == script
    assert msg.response.get_one("Content-Type") == "text/javascript; charset=utf-8"


def test_the_cli_is_asked_about_remote_control_once_a_minute(lists, monkeypatch):
    asked, words = [], ["off", "unset"]
    monkeypatch.setattr(remotelink, "on_at_startup", lambda: asked.append(1) or words.pop(0))
    line = "Remote Control isn&#x27;t on at startup"
    assert line in lists.get("/").text and line in lists.get("/").text and len(asked) == 1
    lists.front._clock.now += web.REMOTE_CONTROL_S
    assert line not in lists.get("/").text and len(asked) == 2


def test_a_service_with_no_store_yet_lists_nothing(make):
    front = make()
    cookie = pair(front)
    assert ask(front, "/", Cookie=cookie).status == 200
    for path in ("/chats", "/p/alpha", f"/s/{uuid.uuid4()}"):
        assert ask(front, path, Cookie=cookie).status == 404


def test_a_paired_phone_is_told_what_there_is_not(make):
    front = make()
    cookie = pair(front)
    assert ask(front, "/static/app.js", Cookie=cookie).status == 404
    assert ask(front, "/nothing", form={}, Cookie=cookie).status == 404
    page = ask(front, "/cert", form={})
    assert page.status == 405 and page.response.get_one("Allow") == "GET"
    page = ask(front, "/", form={}, Cookie=cookie)
    assert page.status == 405 and page.response.get_one("Allow") == "GET"
    page = ask(front, "/logout", Cookie=cookie)
    assert page.status == 405 and page.response.get_one("Allow") == "POST"


# -- a POST is from a page of ours (D42) --------------------------------------------------------


OURS = f"https://{HOST}"


@pytest.mark.parametrize("site", ["same-origin", None])
def test_a_form_of_ours_is_taken(make, site):
    front = make()
    form = {"code": front.pair()["code"], "name": "x"}
    assert ask(front, "/pair", form=form, Origin=OURS, Sec_Fetch_Site=site).status == 303


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": None},
        {"Origin": ""},
        {"Origin": "null"},
        {"Origin": f"https://{BIND}:7444"},
        {"Origin": f"https://{BIND}"},
        {"Origin": f"http://{HOST}"},
        {"Origin": f"HTTPS://{HOST}"},
        {"Origin": f"{OURS}/"},
        {"Origin": f"{OURS}, {OURS}"},
        {"Origin": "https://evil.example"},
        {"Sec_Fetch_Site": "same-site"},
        {"Sec_Fetch_Site": "cross-site"},
        {"Sec_Fetch_Site": "none"},
        {"Sec_Fetch_Site": ""},
        {"browser": False},
    ],
)
def test_and_no_other(make, headers):
    """Refused by the headers alone, and before a code is looked at."""
    front = make()
    form = {"code": front.pair()["code"], "name": "x"}
    msg = ask(front, "/pair", form=form, **headers)
    assert msg.early == 403 and msg.body is None and msg.accumulates is False
    assert front.status()["devices"] == [] and not front.codes._failures
    assert ask(front, "/pair", form=form).status == 303  # the code is as good as it was
    cookie = pair(front)
    msg = ask(front, "/logout", form={"csrf": csrf(cookie)}, Cookie=cookie, **headers)
    assert msg.early == 403 and ask(front, "/", Cookie=cookie).status == 200


def test_two_origins_are_none(make):
    front = make()
    msg = Message(form={"code": "x"})
    msg.request.append("Origin", OURS)
    front._connections.append(web._Tracked(Connection(), web._peer(msg.remote), 0))
    front._on_early(None, msg, "/pair", None)
    assert msg.status == 403


def test_a_name_of_ours_is_an_origin_of_ours(make):
    front = make(web_names="Box.lan")
    form = {"code": front.pair()["code"]}
    assert ask(front, "/pair", form=form, host="box.lan:7443").status == 303
    form = {"code": front.pair()["code"]}
    assert ask(front, "/pair", form=form, host="box.lan:7443", Origin=OURS).status == 403


# -- pairing (§3.4) ---------------------------------------------------------------------------------


def test_a_code_is_for_the_address_it_listens_on(make):
    front = make()
    minted = front.pair()
    code = minted["code"]
    assert webauth.shown_code(code) == code
    assert minted["url"] == f"{OURS}/pair?code={code}"
    assert minted["paused"] == 0 and len(minted["qr"]) == len(minted["qr"][0]) > 21
    front.kept["web_enabled"] = False
    front.apply_settings()
    assert front.pair() is None


def test_a_get_never_uses_a_code_up(make):
    front = make()
    code = front.pair()["code"]
    for _ in range(3):
        msg = ask(front, "/pair", query={"code": code.lower()})
        assert msg.status == 200 and f'<input type="hidden" name="code" value="{code}">' in msg.text
    assert ask(front, "/pair", form={"code": code, "name": "x"}).status == 303


def test_a_paired_browser_never_pairs_twice(make):
    """And the code is not looked at: neither spent nor a failure."""
    front = make()
    cookie = pair(front)
    code = front.pair()["code"]
    for kw in (
        {"query": {"code": code}},
        {"query": {}},
        {"form": {"code": code, "name": "again"}},
        {"form": {"code": "wrong"}},
        {"form": b"\xff"},
    ):
        front._clock.now += 1
        msg = ask(front, "/pair", Cookie=cookie, **kw)
        assert (msg.status, msg.response.get_one("Location"), msg.body) == (303, "/", None)
        assert msg.response.get_one("Set-Cookie") is None
    assert not front.codes._failures and len(front.status()["devices"]) == 1 and len(front.told) == 1
    assert ask(front, "/pair", form={"code": code}, Cookie=cookie, Origin="null").status == 403
    # Logged out it can, with the same code; a cookie that is no good is none.
    ask(front, "/logout", form={"csrf": csrf(cookie)}, Cookie=cookie)
    assert ask(front, "/pair", Cookie=cookie).status == 200
    assert ask(front, "/pair", form={"code": code, "name": "again"}, Cookie=cookie).response.get_one(
        "Location"
    ) == "/"
    assert [row["name"] for row in front.status()["devices"]] == ["again"]


@pytest.mark.parametrize("code", ["", "abc", "ABCD-EFGU", '"><script>alert(1)</script>', "é" * 8])
def test_what_is_no_code_is_not_on_the_page(make, code):
    msg = ask(make(), "/pair", query={"code": code})
    assert msg.status == 200 and '<input type="text" id="code"' in msg.text and "hidden" not in msg.text
    assert "script" not in msg.text and (not code or code not in msg.text)


def test_pairing_lets_a_phone_in_and_tells(make, caplog):
    caplog.set_level(logging.DEBUG, logger="collins")
    front = make()
    code = front.pair()["code"]
    form = {"code": code.lower().replace("-", " "), "name": " My\u202e\u200b\n {phone} <b> "}
    msg = ask(front, "/pair", form=form)
    assert (msg.status, msg.response.get_one("Location"), msg.body) == (303, "/", None)
    set_cookie = msg.response.get_one("Set-Cookie")
    cookie = set_cookie.partition(";")[0]
    device, token = webauth.parse_cookie(cookie, 7443)
    assert set_cookie == webauth.cookie_header(device, token, 7443)
    assert cookie.startswith("__Host-collins_web_7443=")
    [row] = front.status()["devices"]
    assert set(row) == {"id", "name", "created", "last_seen", "source"}
    assert (row["id"], row["name"], row["source"]) == (device, "My {phone} <b>", PHONE)
    assert front.told == [f"A device was paired with the web interface from {PHONE}: My {{phone}} <b>"]
    home = ask(front, "/", Cookie=cookie)
    assert home.status == 200 and "<h1>Collins Projects</h1>" in home.text
    assert f'name="csrf" value="{csrf(cookie)}"' in home.text and token not in home.text
    again = ask(front, "/pair", form={"code": code, "name": "x"})
    assert again.status == 403 and "used already" in again.text and len(front.told) == 1
    ask(front, "/pair", query={"code": code}, page=f"/pair?code={code}")
    for secret in (code, code.replace("-", ""), token, cookie, csrf(cookie), "code=", "Referer"):
        assert secret not in caplog.text and secret not in "".join(front.told)
    assert "'/pair' 303" in caplog.text


@pytest.mark.parametrize("name", ["", " \u200f\n"])
def test_a_phone_with_no_name(make, name):
    front = make()
    pair(front, name)
    assert front.status()["devices"][0]["name"] == "Phone"
    assert ask(front, "/pair", form={"code": front.pair()["code"]}).status == 303


def test_a_cookie_of_another_listener_is_none(make):
    front = make()
    cookie = pair(front)
    assert ask(front, "/", Cookie=cookie.replace("_7443", "_7444")).status == 303
    assert ask(front, "/", Cookie=f"{cookie}; {cookie}").status == 303
    assert ask(front, "/", Cookie=cookie[:-1] + ("A" if cookie[-1] != "A" else "B")).status == 303
    front.kept["web_port"] = 7444
    front.apply_settings()
    front._run.land()
    assert ask(front, "/", Cookie=cookie, host=f"{BIND}:7444").status == 303


def test_ten_wrong_codes_pause_it_and_are_told_once(make):
    front = make()
    good = front.pair()["code"]
    pages = []
    for n in range(10):
        pages.append(ask(front, "/pair", form={"code": "wrong", "name": "x"}, source=f"192.168.1.{30 + n}"))
    assert [page.status for page in pages] == [403] * 10
    assert ["is paused" in page.text for page in pages] == [False] * 9 + [True]
    line = "Pairing with the web interface is paused: 10 wrong codes, the last from 192.168.1.39"
    assert front.told == [line]
    msg = ask(front, "/pair", form={"code": good, "name": "x"})
    assert msg.status == 403 and "is paused" in msg.text and front.status()["devices"] == []
    assert "is paused" in ask(front, "/pair", query={"code": good}).text
    minted = front.pair()
    assert 590 < minted["paused"] <= 600 and front.told == [line]


def test_no_place_for_another_phone(make):
    front = make()
    for _ in range(webauth.DEVICES_MAX):
        front.devices.pair("x", PHONE)
    code = front.pair()["code"]
    msg = ask(front, "/pair", form={"code": code, "name": "x"})
    assert msg.status == 409 and "get a new code" in msg.text and front.told == []
    assert msg.response.get_one("Set-Cookie") is None
    assert "used already" in ask(front, "/pair", form={"code": code, "name": "x"}).text


def test_a_phone_that_cannot_be_saved_is_not_paired(make, tmp_path):
    front = make()
    code = front.pair()["code"]
    (tmp_path / "web").rmdir()
    msg = ask(front, "/pair", form={"code": code, "name": "x"})
    assert msg.status == 500 and "Get a new code" in msg.text
    assert msg.response.get_one("Set-Cookie") is None and front.told == []
    assert front.status()["devices"] == []


def test_a_notification_that_fails_costs_no_pairing(make, caplog):
    front = make()
    front._notify = lambda *_a: 1 / 0
    assert ask(front, "/", Cookie=pair(front)).status == 200
    assert "could not be posted" in caplog.text


@pytest.mark.parametrize(
    "kw",
    [
        {"form": b"code=\xff\xfe"},
        {"form": {"code": "x", "name": "n" * (web.FIELD_MAX + 1)}},
        {"form": b"&".join(b"a=1" for _ in range(web.FIELDS_MAX + 1))},
        {"form": {"code": "x"}, "Content_Type": "text/plain"},
        {"form": {"code": "x"}, "Content_Type": None},
    ],
)
def test_a_form_that_cannot_be_read_spends_nothing(make, kw):
    front = make()
    msg = ask(front, "/pair", **kw)
    assert msg.status == 400 and "could not read" in msg.text and not front.codes._failures
    longest = {"code": "x", "name": "n" * web.FIELD_MAX}
    assert ask(front, "/pair", form=longest, Content_Type=f"{web.FORM}; charset=UTF-8").status == 403


def test_a_phone_unpairs_itself(make):
    front = make()
    mine, other = pair(front, "mine"), pair(front, "other")
    msg = ask(front, "/logout", form={"csrf": csrf(other)}, Cookie=mine)
    assert msg.status == 403 and len(front.status()["devices"]) == 2
    msg = ask(front, "/logout", form={"csrf": csrf(mine)}, Cookie=mine, page="/")
    assert (msg.status, msg.response.get_one("Location")) == (303, "/pair")
    assert msg.response.get_one("Set-Cookie") == webauth.cleared_cookie_header(7443)
    assert [row["name"] for row in front.status()["devices"]] == ["other"]
    assert ask(front, "/", Cookie=mine).status == 303 and ask(front, "/", Cookie=other).status == 200


def test_unpairing_that_cannot_be_saved_says_so_and_holds(make, tmp_path, monkeypatch):
    front = make()
    cookie = pair(front)

    def full(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(front._device_file, "_save", full)
    msg = ask(front, "/logout", form={"csrf": csrf(cookie)}, Cookie=cookie)
    assert msg.status == 500 and "could not write that down" in msg.text
    assert msg.response.get_one("Set-Cookie") == webauth.cleared_cookie_header(7443)
    assert ask(front, "/", Cookie=cookie).status == 303 and front.status()["devices"] == []
    monkeypatch.undo()
    front._device_file.write(webauth.parse_cookie(cookie, 7443)[0], None)  # it can again
    assert json.loads((tmp_path / "web" / webcert.DEVICES_FILE).read_text()) == {}


def test_a_revoked_phone_is_out_at_its_next_request(make):
    front = make()
    mine, other = pair(front, "mine"), pair(front, "other")
    assert ask(front, "/", Cookie=mine).status == 200
    ids = {row["name"]: row["id"] for row in front.status()["devices"]}
    assert front.revoke(ids["mine"]) == 1 and front.revoke(ids["mine"]) == 0 and front.revoke("nobody") == 0
    for asked in (
        ask(front, "/", Cookie=mine),
        ask(front, "/logout", form={"csrf": csrf(mine)}, Cookie=mine, page="/"),
    ):
        assert (asked.status, asked.response.get_one("Location")) == (303, "/pair")
    assert ask(front, "/", Cookie=other).status == 200
    pair(front, "third")
    assert front.revoke("all") == 2 and front.revoke("all") == 0 and front.status()["devices"] == []
    assert ask(front, "/", Cookie=other).status == 303


def test_the_devices_outlive_the_service(make):
    cookie = pair(make())
    assert ask(make(), "/", Cookie=cookie).status == 200


def test_the_language_is_the_browsers(make):
    front = make()
    assert '<html lang="de">' in ask(front, Accept_Language="de-DE,de;q=0.9,en;q=0.8").text
    assert '<html lang="en">' in ask(front, Accept_Language="ja,en").text


# -- accepting ---------------------------------------------------------------------------------


def _track(front, port, since=None):
    conn = Connection(port=port)
    since = front._clock.now if since is None else since
    front._connections.append(web._Tracked(conn, web._peer(conn.remote), since))
    return conn


def test_a_connection_from_nowhere_known_is_not_admitted(make):
    front = make()
    assert front._admit(_address(PHONE))
    assert not front._admit(_address("192.168.2.5"))
    assert not front._admit(None)
    assert not front._admit(Gio.UnixSocketAddress.new("/tmp/x"))


def test_the_cap_and_a_closed_connection_freeing_a_place(make):
    front = make()
    conns = [_track(front, 40000 + n) for n in range(web.CONNECTIONS_MAX)]
    assert not front._admit(_address(PHONE))
    conns[3].closed = True
    assert front._admit(_address(PHONE))
    assert len(front._connections) == web.CONNECTIONS_MAX - 1


def test_a_refused_address_is_logged_once_a_minute(make, caplog):
    caplog.set_level(logging.INFO, logger=web.__name__)
    front = make()
    caplog.clear()
    for _ in range(5):
        front._admit(_address("192.168.2.5"))
    front._admit(_address("192.168.2.6"))
    assert [r.message.count("refused") for r in caplog.records] == [1, 1]
    front._clock.now += web.REFUSED_LOG_S
    front._admit(_address("192.168.2.5"))
    assert len(caplog.records) == 3
    for n in range(300):
        front._admit(_address(f"10.1.{n // 256}.{n % 256}"))
    assert len(front._refused) == web.REFUSED_LOG_MAX


def test_a_connection_that_is_not_admitted_is_closed_before_tls(make):
    front = make()

    class Incoming(Connection):
        def get_remote_address(self):
            return self.remote

        def get_local_address(self):
            return _address(BIND)

        def get_socket(self):
            raise AssertionError("a refused connection got that far")

    conn = Incoming("192.168.2.5")
    assert front._on_incoming(None, conn, None) is True
    assert conn.closed and front._connections == []
    # And one that is admitted and then cannot be taken leaves nothing open.
    conn = Incoming()
    assert front._on_incoming(None, conn, None) is True
    assert conn.closed


def test_the_sweep_ends_what_is_a_minute_old(make):
    front = make()
    now = front._clock.now
    old, young = _track(front, 40000, now - 61), _track(front, 40001, now - 59)
    assert front._on_sweep() is GLib.SOURCE_CONTINUE
    assert old.closed and not young.closed
    young.closed = True
    front._sweep_source = 77
    assert front._on_sweep() is GLib.SOURCE_REMOVE  # nothing tracked, no timer
    assert front._sweep_source == 0


def test_an_accept_ends_what_is_a_minute_old_too(make):
    front = make()
    old = _track(front, 40000, front._clock.now - 60)
    assert front._admit(_address(PHONE)) and old.closed


# -- the settings --------------------------------------------------------------------------------


def test_off_it_does_nothing(make):
    front = make(web_enabled=False)
    assert front.listened == [] and front._daily_source == 0
    status = front.status()
    assert status["enabled"] is False and status["listening"] is False
    assert (status["url"], status["problem"]) == ("", "")


def test_on_it_listens_and_says_where(make):
    front = make()
    assert front.listened == [(BIND, 7443)]
    status = front.status()
    assert status["url"] == f"https://{BIND}:7443/" and status["problem"] == ""
    assert status["cert_sha256"] == webcert.fingerprint(DER)
    assert status["cert_expires"] == 2_000_000_000 and "cert_replaced" not in status
    assert make(web_bind="fd00::5", web_allowed_sources="fd00::/8").status()["url"] == "https://[fd00::5]:7443/"


@pytest.mark.parametrize(
    "settings, problem",
    [
        ({"web_bind": ""}, "bind"),
        ({"web_bind": "8.8.8.8"}, "bind"),
        ({"web_bind": "box.lan"}, "bind"),
        ({"web_port": 443}, "port"),
        ({"web_port": 65536}, "port"),
        ({"web_port": True}, "port"),
    ],
)
def test_a_setting_that_cannot_stand_leaves_nothing_listening(make, settings, problem):
    front = make(**settings)
    status = front.status()
    assert status["problem"] == problem and not status["listening"] and front.listened == []


@pytest.mark.parametrize("bind", ["*", "0.0.0.0"])
def test_on_every_address_it_goes_by_the_one_a_request_came_in_on(make, monkeypatch, bind):
    held = [ipaddress.ip_address(a) for a in ("192.168.1.20", "10.0.0.7", "127.0.0.1")]
    monkeypatch.setattr(web.webauth, "machine_addresses", lambda _bind: held)
    front = make(web_bind=bind, web_allowed_sources="*", web_names="box.lan")
    status = front.status()
    assert status["listening"] and status["url"] == "https://192.168.1.20:7443/"
    assert front.pair()["url"].startswith("https://192.168.1.20:7443/pair?code=")
    assert ask(front).status == 200
    assert ask(front, host="10.0.0.7:7443", local="10.0.0.7", source="8.8.8.8").status == 200
    assert ask(front, host="box.lan:7443", local="10.0.0.7").status == 200
    # Another of its addresses, the wildcard itself, a name somebody points here.
    for host in ("192.168.1.20:7443", "0.0.0.0:7443", "[::]:7443", "evil.example:7443"):
        assert ask(front, host=host, local="10.0.0.7").status == 421, host
    assert ask(front, "/collins.mobileconfig").status == 200


def test_an_address_that_comes_later_is_said_or_renewed_for(make, monkeypatch):
    held = [ipaddress.ip_address(a) for a in ("172.17.0.1", "127.0.0.1")]  # offline, and a bridge
    monkeypatch.setattr(web.webauth, "machine_addresses", lambda _bind: list(held))
    front = make(web_bind="*")
    front._on_address_look()
    assert front.status()["problem"] == "" and not front._run.jobs
    held.insert(0, ipaddress.ip_address("192.168.1.20"))
    status = front.status()
    assert (status["problem"], status["detail"]) == ("cert-address", "192.168.1.20")
    front._on_address_look()  # nobody is paired: nobody trusts it yet
    front._run.land()
    assert front.status()["problem"] == "" and not front._run.jobs
    monkeypatch.setattr(front._device_file, "read", lambda: {"a phone": {}})
    held.insert(0, ipaddress.ip_address("10.9.9.9"))
    front._on_address_look()
    assert not front._run.jobs and front._missing_address() == "10.9.9.9"


def test_a_kernel_that_binds_anything_is_said_and_served(make, caplog):
    front = make(own=lambda address: True)
    status = front.status()
    assert status["problem"] == "nonlocal-bind" and status["listening"]
    front.apply_settings()
    assert caplog.text.count("bind any address") == 1
    assert ask(front).status == 403  # by a range


def test_a_probe_that_fails_counts_as_the_machine(make):
    def own(_address):
        raise OSError("no descriptors")

    front = make(own=own)
    assert front.status()["problem"] == "nonlocal-bind" and ask(front).status == 403


def test_switching_off_ends_the_connections_and_the_timers(make):
    front = make()
    conn = _track(front, 40000)
    front.kept["web_enabled"] = False
    front.apply_settings()
    assert conn.closed and not front.status()["listening"]
    assert front._daily_source == front._sweep_source == front._retry_source == 0


def test_a_new_list_is_the_next_requests_with_the_listener_left_alone(make):
    front = make()
    conn = _track(front, 40000)
    front.kept["web_allowed_sources"] = "192.168.2.0/24"
    front.apply_settings()
    assert ask(front).early == 403 and ask(front, source="192.168.2.5").status == 200
    front._run.land()
    assert front.listened == [(BIND, 7443)] and not conn.closed


def test_a_landing_for_settings_that_have_moved_starts_nothing(make):
    front = make(serve=False)
    front.start()
    front.kept["web_bind"] = "192.168.1.30"
    front.apply_settings()
    assert len(front._run.jobs) == 1  # one certificate at a time
    front._run.land()
    assert front.listened == [] and len(front._run.jobs) == 1
    front._run.land()
    assert front.listened == [("192.168.1.30", 7443)]
    assert front._certificate.bind == front.settings.bind


@pytest.mark.parametrize("how", ["off", "stop"])
def test_a_landing_after_the_end_starts_nothing(make, how):
    front = make(serve=False)
    front.start()
    if how == "stop":
        front.stop()
    else:
        front.kept["web_enabled"] = False
        front.apply_settings()
    front._run.land()
    assert front.listened == [] and front._certificate is None


def test_another_address_is_another_listener_and_never_the_old_certificate(make):
    front = make()
    conn = _track(front, 40000)
    front.kept["web_bind"] = "192.168.1.30"
    front.apply_settings()
    assert conn.closed and not front.status()["listening"] and front.status()["cert_sha256"] == ""
    front._run.land()
    assert front.status()["url"] == "https://192.168.1.30:7443/"


def test_no_certificate_is_no_listener_and_the_reason(make):
    front = make()
    failed = webcert.Result(ok=False, problem="openssl", detail="not there")
    front._obtain = lambda asked, renew=False: web.Certificate(failed)
    front.apply_settings()
    front._run.land()
    status = front.status()
    assert not status["listening"] and (status["problem"], status["detail"]) == ("openssl", "not there")
    # Off and on again looks for it at once, as the problem's sentence says.
    failed = webcert.Result(ok=False, problem="cert", detail="now")
    front._obtain = lambda asked, renew=False: web.Certificate(failed)
    for on in (False, True):
        front.kept["web_enabled"] = on
        front.apply_settings()
    front._run.land()
    assert front.status()["problem"] == "cert"


def renewed(result, asked=None):
    """What the worker comes back with, and what it was asked."""

    def obtain(settings, renew=False):
        if asked is not None:
            asked.append(renew)
        good = object() if result.ok else None
        return web.Certificate(result, settings.bind, good, b"another" if result.ok else b"")

    return obtain


NEW = webcert.Result(
    ok=True, made=True, sans=(f"IP:{BIND}",), not_after=2_100_000_000, made_at=1_800_000_000,
    replaced="ab" * 32,
)  # fmt: skip


def test_a_renewal_swaps_the_certificate_under_the_listener(make):
    front = make()
    cookie, conn, asked = pair(front), _track(front, 40000), []
    before = front.status()
    front._obtain = renewed(NEW, asked)
    assert front.renew_certificate() and front.renew_certificate()  # twice is one
    assert front.status() == before and len(front._run.jobs) == 1
    front._run.land()
    after = front.status()
    assert asked == [True] and front._run.jobs == []
    assert after["cert_sha256"] == webcert.fingerprint(b"another") and after["cert_expires"] == NEW.not_after
    assert after["cert_replaced"] == NEW.made_at and after["problem"] == ""
    assert after["listening"] and front.listened == [(BIND, 7443)] and not conn.closed
    assert after["devices"] == before["devices"] and ask(front, "/", Cookie=cookie).status == 200


def test_a_renewal_that_fails_leaves_the_old_one_served(make):
    front = make()
    before = front.status()
    front._obtain = renewed(webcert.Result(ok=False, problem="openssl", detail="not there"))
    assert front.renew_certificate()
    front._run.land()
    after = front.status()
    assert (after.pop("problem"), after.pop("detail")) == ("openssl", "not there")
    assert after == {key: before[key] for key in after} and after["listening"] and ask(front).status == 200
    assert front.renew_certificate() and front.status()["problem"] == ""  # until this one says
    front._obtain = renewed(NEW)
    front._run.land()
    assert front.status()["problem"] == "" and front.status()["cert_replaced"]
    # The daily look finds the certificate as it is: the failure still stands.
    front._not_renewed = ("cert", "")
    front._obtain = renewed(webcert.Result(ok=True))
    front._ensure()
    front._run.land()
    assert front.status()["problem"] == "cert"
    front.apply_settings()
    assert front.status()["problem"] == ""


def test_a_renewal_with_no_thread_to_be_had(make):
    front = make()

    def none(_work, _landed):
        raise RuntimeError("can't start new thread")

    front._run = none
    assert front.renew_certificate()
    status = front.status()
    assert status["problem"] == "cert" and "new thread" in status["detail"] and status["listening"]
    assert not front._ensuring and not front._renewing


def test_a_renewal_waits_for_the_certificate_being_made(make):
    front, asked = make(serve=False), []
    front._obtain = renewed(NEW, asked)
    front.start()
    assert front.renew_certificate() and len(front._run.jobs) == 1
    front._run.land()
    assert len(front._run.jobs) == 1
    front._run.land()
    assert asked == [False, True] and front._run.jobs == [] and front.listened == [(BIND, 7443)]


def test_a_renewal_with_no_certificate_yet_is_a_start_until_it_is_made(make):
    """What a window shows it by, with nothing listening."""
    front = make(serve=False)
    failed = webcert.Result(ok=False, problem="openssl", detail="not there")
    front._obtain = renewed(failed)
    front.start()
    front._run.land()
    assert front.status()["problem"] == "openssl"
    for result, problem in ((failed, "openssl"), (NEW, "")):
        front._obtain = renewed(result)
        assert front.renew_certificate()
        status = front.status()
        assert status["enabled"] and not status["listening"]
        assert (status["problem"], status["detail"]) == ("", "")
        front._run.land()
        assert front.status()["problem"] == problem
    assert front.status()["listening"]
    # A port that is taken is another matter: that stands until it is had.
    front._failure = ("listen", "in use")
    assert front.renew_certificate() and front.status()["problem"] == "listen"


@pytest.mark.parametrize("key, gone", [
    ("web_bind", ""), ("web_port", 80), ("web_bind", "192.168.1.30"), ("web_names", "box.lan"),
])  # fmt: skip
def test_a_renewal_does_not_outlive_its_address(make, key, gone):
    front, asked = make(), []
    front._obtain = renewed(webcert.Result(ok=True), asked)
    front._ensure()
    assert front.renew_certificate() and front._renew  # waits for the one being looked for
    was, front.kept[key] = front.kept[key], gone
    front.apply_settings()
    assert not front._renew
    while front._run.jobs:
        front._run.land()
    front.kept[key] = was
    front.apply_settings()
    while front._run.jobs:
        front._run.land()
    assert asked and not any(asked)


def test_nothing_to_renew_for(make):
    front = make(serve=False)
    assert not front.renew_certificate()  # not started
    front.start()
    front._run.land()
    for key, value in (("web_enabled", False), ("web_bind", "8.8.8.8"), ("web_port", 80)):
        was, front.kept[key] = front.kept[key], value
        front.apply_settings()
        assert not front.renew_certificate(), key
        front.kept[key] = was
    # Asked for, and switched off before it was made: not made at the next start.
    front.apply_settings()
    while front._run.jobs:
        front._run.land()
    asked = []
    front._obtain = renewed(NEW, asked)
    front._ensure()
    assert front.renew_certificate()
    for on in (False, True):
        front.kept["web_enabled"] = on
        front.apply_settings()
    while front._run.jobs:
        front._run.land()
    assert asked == [False] or asked == [False, False]


# -- a revoke that cannot be written ---------------------------------------------------


def _no_room(front):
    """No write of `devices.json` works from here on, and removing it does: what
    is in the way of the temporary file is a directory. What puts that right."""
    blocked = front.webdir / f"{webcert.DEVICES_FILE}.tmp"
    blocked.mkdir()
    return blocked.rmdir


def _on_file(front):
    return webauth.DeviceFile(front.webdir / webcert.DEVICES_FILE).read()


def _names(devices):
    return sorted(row["name"] for row in devices.values())


def test_an_unsaved_revoke_is_tried_again_until_it_is_saved(make):
    front = make()
    lost, kept = pair(front, "Lost"), pair(front, "Kept")
    assert front.status()["devices_unsaved"] is False and not front._devices_source
    room = _no_room(front)
    device = webauth.parse_cookie(lost, 7443)[0]
    with pytest.raises(OSError):
        front.revoke(device)
    assert ask(front, "/", Cookie=lost).status == 303 and ask(front, "/", Cookie=kept).status == 200
    assert front.status()["devices_unsaved"] is True and _names(_on_file(front)) == ["Kept", "Lost"]
    timer = front._devices_source
    assert timer and GLib.MainContext.default().find_source_by_id(timer)
    assert front._retry_devices() is GLib.SOURCE_CONTINUE
    assert front._devices_source == timer and front.status()["devices_unsaved"] is True
    with pytest.raises(OSError):
        front.revoke(webauth.parse_cookie(kept, 7443)[0])
    assert front._devices_source == timer  # one timer, whatever is unsaved
    room()
    GLib.source_remove(timer)  # as its callback's answer does
    assert front._retry_devices() is GLib.SOURCE_REMOVE
    assert not front._devices_source and front.status()["devices_unsaved"] is False and _on_file(front) == {}


def test_a_later_pairing_saves_the_revoke_too(make):
    front = make()
    lost = pair(front, "Lost")
    room = _no_room(front)
    msg = ask(front, "/logout", form={"csrf": csrf(lost)}, Cookie=lost)  # a revoke as any other
    assert msg.status == 500 and front._devices_source and front.status()["devices_unsaved"]
    timer = front._devices_source
    room()
    pair(front, "New")
    assert _names(_on_file(front)) == ["New"] and front.status()["devices_unsaved"] is False
    assert not front._devices_source and not GLib.MainContext.default().find_source_by_id(timer)


def test_a_stop_saves_the_revoke_if_it_can(make, caplog):
    front = make()
    lost = pair(front, "Lost")
    pair(front, "Kept")
    room = _no_room(front)
    with pytest.raises(OSError):
        front.revoke(webauth.parse_cookie(lost, 7443)[0])
    room()
    front.stop()
    assert _names(_on_file(front)) == ["Kept"] and not front._devices_source and caplog.records == []


def test_a_stop_with_the_revoke_unsaved_removes_the_file(make, caplog):
    front = make()
    lost, kept = pair(front, "Lost"), pair(front, "Kept")
    room = _no_room(front)
    with pytest.raises(OSError):
        front.revoke(webauth.parse_cookie(lost, 7443)[0])
    front._close_listener = lambda: 1 / 0  # whatever else goes wrong with the stop
    with pytest.raises(ZeroDivisionError):
        front.stop()
    del front._close_listener
    assert not (front.webdir / webcert.DEVICES_FILE).exists() and not front._devices_source
    [said] = caplog.records
    assert said.levelname == "WARNING" and "every phone has to be paired again" in said.getMessage()
    room()
    again = webauth.DeviceFile(front.webdir / webcert.DEVICES_FILE)
    book = webauth.DeviceBook(again.read, again.write)
    assert again.read() == {} and not book.check(lost, 7443) and not book.check(kept, 7443)


def test_a_stop_that_can_neither_write_nor_remove_says_so(make, caplog, monkeypatch):
    front = make()
    lost = pair(front, "Lost")
    room = _no_room(front)
    with pytest.raises(OSError):
        front.revoke(webauth.parse_cookie(lost, 7443)[0])
    monkeypatch.setattr(front._device_file, "discard", lambda: (_ for _ in ()).throw(OSError("read-only")))
    front.stop()
    [said] = caplog.records
    assert said.levelname == "ERROR" and "read-only" in said.getMessage()
    assert _names(_on_file(front)) == ["Lost"]
    room()


@pytest.mark.parametrize("stamp", [False, True])
def test_a_stop_with_no_revoke_unsaved_touches_nothing(make, monkeypatch, stamp):
    front = make()
    cookie = pair(front, "Kept")
    path = front.webdir / webcert.DEVICES_FILE
    if stamp:  # last_seen could not be written: that lets nobody back in
        room = _no_room(front)
        device = webauth.parse_cookie(cookie, 7443)[0]
        front._device_file._devices[device]["last_seen"] = 0
        front.devices.touch(device)
        assert front._device_file._behind and not front._devices_source
        assert front.status()["devices_unsaved"] is False
        room()
    before = path.stat()
    front.stop()
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_the_worker_never_raises(tmp_path):
    def broken(*_a, **_k):
        raise RuntimeError("boom")

    front = web.WebFront(tmp_path, SETTINGS.get, own=nobody, ensure=broken)
    got = front._obtain(front._read_settings())
    assert got.tls is None and got.result.problem == "cert" and "boom" in got.result.detail


def test_a_certificate_that_replaced_another_says_when(make):
    front = make()
    result = webcert.Result(ok=True, not_after=9, made_at=5, replaced="cd" * 32)
    front._certificate = web.Certificate(result, front.settings.bind, object(), DER)
    assert front.status()["cert_replaced"] == 5


def test_an_address_that_is_taken_is_tried_again(tmp_path):
    """On a real socket, a loopback one: what `_listen` leaves behind."""
    holder = Gio.SocketListener()
    port = holder.add_any_inet_port(None)
    try:
        settings = {**SETTINGS, "web_bind": "127.0.0.1", "web_port": port}
        front = web.WebFront(tmp_path, settings.get, own=nobody)
        front.running = True
        front.settings = front._read_settings()
        front._certificate = web.Certificate(webcert.Result(ok=True), front.settings.bind, object(), DER)
        front._listen()
        status = front.status()
        assert status["problem"] == "listen" and status["detail"] and not status["listening"]
        assert front._retry_source
        holder.close()
        GLib.source_remove(front._retry_source)
        assert front._retry() is GLib.SOURCE_REMOVE
        assert front.status()["listening"] and front.status()["problem"] == "" and not front._retry_source
        front.stop()
        assert not front.status()["listening"]
    finally:
        holder.close()


def test_the_checks_own_timeouts_need_the_debug_api(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLINS_WEB_IDLE_S", "2")
    monkeypatch.setenv("COLLINS_WEB_TOTAL_S", "4")
    plain = web.WebFront(tmp_path, SETTINGS.get)
    assert (plain.idle_s, plain.total_s) == (web.CONNECTION_IDLE_S, web.CONNECTION_TOTAL_S) == (30, 60)
    checked = web.WebFront(tmp_path, SETTINGS.get, debug=True)
    assert (checked.idle_s, checked.total_s) == (2, 4)


# -- the pages -----------------------------------------------------------------------------------------


def test_what_goes_in_a_page_is_escaped():
    page = webpages.render_cert({"fingerprint": '<b a="1">&\'</b>'}, "en")
    assert "&lt;b a=&quot;1&quot;&gt;&amp;&#x27;&lt;/b&gt;" in page and "<b a" not in page


@pytest.mark.parametrize("lang", [code for code, _name in i18n.LANGUAGES if code])
def test_the_pages_keep_to_the_policy(lang):
    """No inline style or script, nothing from elsewhere, a viewport."""
    pages = [webpages.render_cert({"fingerprint": "AB"}, lang), webpages.render_unpaired({}, lang)]
    pages += [webpages.render_pair({"code": "", "notice": n}, lang) for n in ("", *webpages.PAIR_NOTICES)]
    pages += [webpages.render_pair({"code": "AB", "notice": ""}, lang)]
    errors = (400, 403, 404, 405, 411, 413, 429, 500, 502, 418)
    pages += [webpages.render_error({"status": n}, lang) for n in errors]
    for page in pages:
        assert page.startswith("<!DOCTYPE html>") and f'<html lang="{lang}">' in page
        assert "style=" not in page and "<style" not in page and "<script" not in page and "http" not in page
        assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in page
        assert page.count("<h1>") == 1
    assert "url(" not in webpages.CSS and "@import" not in webpages.CSS


@pytest.mark.parametrize(
    "header, lang",
    [
        (None, "en"),
        ("", "en"),
        ("fr", "fr"),
        ("DE-at;q=0.8", "de"),
        ("ja, es-MX;q=0.5, de", "es"),
        ("deutsch", "en"),
        ("*", "en"),
        ("en-US,de", "en"),
        ("en;q=0, de", "de"),
        ("fr; q=0.000 ,es", "es"),
        ("de;Q=0", "en"),
        ("fr;q=0.01,de", "fr"),
        ("<script>", "en"),
    ],
)
def test_the_language_asked_for(header, lang):
    assert webpages.language_for(header) == lang


# -- the service's core ------------------------------------------------------------------------------------


def test_a_client_switches_it_and_reads_how_it_is_doing(app_state, projects_dir, tmp_path, monkeypatch):
    import inproc

    from collins.service.core import ServiceCore
    from collins.store import SessionStore

    monkeypatch.setenv("COLLINS_WEB_DIR", str(tmp_path / "web"))
    state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=state, state_dir=tmp_path / "pty")
    core.start_store(SessionStore(state))
    client = inproc.LoopbackServer(core).connect(lambda *_a: None, lambda *_a: None)

    def switch(key, value):
        client.request({"t": "state.set", "key": "settings", "entry": key, "value": value})
        return client.request({"t": "web.status"})

    try:
        # Set before `start_web`, a setting waits for it.
        assert switch("web_enabled", True)["enabled"] is False
        core.start_web()
        assert client.request({"t": "web.status"})["problem"] == "bind"
        applied = []
        monkeypatch.setattr(core.web, "apply_settings", lambda: applied.append(1))
        for key, value in (("web_port", 7444), ("web_names", "box.lan"), ("web_allowed_sources", "10.0.0.1")):
            switch(key, value)
        assert len(applied) == 3
        switch("web_port", 7444)  # what it was already
        switch("git_log_page", 30)
        assert len(applied) == 3
        monkeypatch.setattr(core.web, "apply_settings", lambda: 1 / 0)
        switch("web_enabled", False)  # saved all the same
        assert state.get_setting("web_enabled") is False
        core.stop_web()
        assert core.web.running is False
    finally:
        core.shutdown()


def test_a_code_over_the_api_and_a_row_in_the_history(app_state, projects_dir, tmp_path, monkeypatch):
    import inproc

    from collins.api import protocol
    from collins.api.protocol import RequestRefused
    from collins.service.core import ServiceCore
    from collins.store import SessionStore

    monkeypatch.setenv("COLLINS_WEB_DIR", str(tmp_path / "web"))
    state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=state, state_dir=tmp_path / "pty")
    core.start_store(SessionStore(state))
    client = inproc.LoopbackServer(core).connect(lambda *_a: None, lambda *_a: None)
    try:
        with pytest.raises(RequestRefused) as refused:
            client.request({"t": "web.pair"})
        assert refused.value.error == "refused"
        assert refused.value.details == {"reason": protocol.WEB_NOT_LISTENING, "problem": ""}
        core.web._serving = (webauth.parse_address(BIND), 7443)
        reply = client.request({"t": "web.pair"})
        assert reply["url"] == f"{OURS}/pair?code={reply['code']}" and reply["paused"] == 0
        assert core.web.codes.redeem(reply["code"], PHONE)
        core.web.webdir.mkdir()
        core.web.devices.pair("Phone", PHONE)
        assert client.request({"t": "web.status"})["devices"][0]["name"] == "Phone"
        core.web._tell(web.PAIRED_MSGID, source=PHONE, name="{x}")
        [row] = core.notifications.center.rows()
        assert (row.kind, row.session_id, row.title, row.read) == ("web", "", "Web interface", False)
        assert row.body == f"A device was paired with the web interface from {PHONE}: {{x}}"
        assert state.get_notifications()[0]["msgid"] == web.PAIRED_MSGID
    finally:
        core.shutdown()


@pytest.mark.parametrize("command, subscribed, runs", [("tell", False, 2), ("tell", True, 0), ("", False, 0)])
def test_a_pairing_and_a_pause_run_the_notify_command_with_nobody_there(
    app_state, projects_dir, tmp_path, monkeypatch, command, subscribed, runs
):
    import inproc

    from collins.service.core import ServiceCore
    from collins.store import SessionStore

    monkeypatch.setenv("COLLINS_WEB_DIR", str(tmp_path / "web"))
    state = app_state.AppState(migrate=True, device=False)
    state.set_setting("notify_command", command)
    core = ServiceCore(state=state, state_dir=tmp_path / "pty")
    core.start_store(SessionStore(state))
    client = inproc.LoopbackServer(core).connect(lambda *_a: None, lambda *_a: None)
    ran = []
    core.notifications._run_async = lambda fn: fn()
    core.notifications._run = lambda template, env: ran.append((template, env)) or (0, "")
    try:
        if subscribed:
            client.request({"t": "subscribe"})
        core.web.webdir.mkdir()
        device, _token = core.web.devices.pair(" $(id)\u2028\x00 {name} " + "x" * 80, PHONE)
        name = core.web._device_file.read()[device]["name"]
        core.web._tell(web.PAIRED_MSGID, source=PHONE, name=name)
        core.web._on_locked(PHONE)
        assert len(ran) == runs and len(core.notifications.center.rows()) == 2
        for (template, env), end in zip(ran, (f"{PHONE}: {name}", f"the last from {PHONE}"), strict=False):
            assert template == "tell" and env["COLLINS_NOTIFY_BODY"].endswith(end)
            assert len(env["COLLINS_NOTIFY_BODY"].splitlines()) == 1
            given = {key[15:]: env[key] for key in env if key.startswith("COLLINS_NOTIFY_")}
            del given["BODY"]
            assert given == {"KIND": "web", "TITLE": "Web interface", "SESSION": "", "PROJECT": "", "URL": ""}
    finally:
        core.shutdown()


def test_a_client_revokes_and_renews(app_state, projects_dir, tmp_path, monkeypatch):
    import inproc

    from collins.api import protocol
    from collins.api.protocol import RequestRefused
    from collins.service.core import ServiceCore
    from collins.store import SessionStore

    monkeypatch.setenv("COLLINS_WEB_DIR", str(tmp_path / "web"))
    state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=state, state_dir=tmp_path / "pty")
    core.start_store(SessionStore(state))
    client = inproc.LoopbackServer(core).connect(lambda *_a: None, lambda *_a: None)

    def revoke(device):
        return client.request({"t": "web.revoke", "device": device})["revoked"]

    try:
        core.web.webdir.mkdir()
        one, two, three = (core.web.devices.pair(name, PHONE)[0] for name in ("a", "b", "c"))
        assert revoke(one) == 1
        with pytest.raises(RequestRefused) as refused:
            revoke(one)
        assert refused.value.error == "invalid"
        with monkeypatch.context() as broken:
            broken.setattr(core.web._device_file, "_save", lambda *_a: (_ for _ in ()).throw(OSError("full")))
            with pytest.raises(RequestRefused) as refused:
                revoke(two)
            assert refused.value.error == "failed" and refused.value.details == {"error": "full"}
            assert refused.value.msgid.endswith("If the service restarts before this is saved, revoke again.")
            with pytest.raises(RequestRefused) as refused:
                revoke(two)  # tried again, and not "no such device"
            assert refused.value.error == "failed"
            status = client.request({"t": "web.status"})
            assert [row["id"] for row in status["devices"]] == [three] and status["devices_unsaved"] is True
        saved = tmp_path / "web" / webcert.DEVICES_FILE
        assert set(json.loads(saved.read_text())) == {two, three}
        assert core.web._devices_source
        assert revoke(two) == 1 and set(json.loads(saved.read_text())) == {three}
        assert not core.web._devices_source
        with pytest.raises(RequestRefused) as refused:
            revoke(two)
        assert refused.value.error == "invalid"
        assert revoke("all") == 1 and json.loads(saved.read_text()) == {} and revoke("all") == 0
        assert not core.web._devices_source
        assert client.request({"t": "web.status"})["devices_unsaved"] is False
        # Switched off, it has no address to make a certificate for.
        with pytest.raises(RequestRefused) as refused:
            client.request({"t": "web.renew-cert"})
        assert refused.value.error == "refused"
        assert refused.value.details == {"reason": protocol.WEB_NOT_LISTENING, "problem": ""}
        monkeypatch.setattr(core.web, "renew_certificate", lambda: True)
        assert client.request({"t": "web.renew-cert"}) == {}
        # No session tool, and nothing the service asks itself for, reaches these.
        from collins import mcptools
        from collins.service.core import ASKABLE

        assert not [name for name in (*ASKABLE, *mcptools.TOOLS) if str(name).startswith("web")]
    finally:
        core.shutdown()


def test_a_core_with_no_state_has_none(tmp_path):
    import inproc

    from collins.api.protocol import RequestRefused
    from collins.service.core import ServiceCore

    core = ServiceCore(state_dir=tmp_path / "pty")
    client = inproc.LoopbackServer(core).connect(lambda *_a: None, lambda *_a: None)
    try:
        core.start_web()
        core.stop_web()
        for request in ({"t": "web.status"}, {"t": "web.pair"}, {"t": "web.revoke", "device": "all"},
                        {"t": "web.renew-cert"}):  # fmt: skip
            with pytest.raises(RequestRefused) as refused:
                client.request(request)
            assert refused.value.error == "unknown"
    finally:
        core.shutdown()
