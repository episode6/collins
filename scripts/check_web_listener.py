#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for the web interface's listener (collins/service/web.py)
over real sockets: no window, a scratch service and `web_client.Phone`, which
sends what a browser sends.

The service makes its own certificate, and the check trusts that one alone, as
a phone does. On loopback, with this check's address on the list by itself:

- `/cert`, the two files and the CSS, each with the headers of every response;
- pairing: every page but the public ones is `/pair` without a cookie, the code
  `web.pair` gives is typed in from its page, once, and the phone is listed, let
  in, told of in a notification and unpaired; a POST from anywhere but a page of
  ours (another port, `null`, no `Origin`: no browser) uses no code up, and ten
  wrong codes pause it all, which is one more notification;
- `collins-service --web-pair` prints the same whether or not a terminal reads
  it, and no code, token or cookie is in what the service logged;
- `--web-devices` and `--web-unpair`: a phone is out at its next request; and a
  renewed certificate, which the old one's anchor refuses and which unpairs nobody;
- the projects, one project and one session of a staged store, by the paired
  phone: whatever is in a name or a title is text, and the address on the list is
  the one that answers;
- a session's attachments: each kind under its type and policy, a video by parts,
  a download by its name, and a phone that goes away while one is read;
- what a phone starts, with a stub CLI in a pty of the service's: a project put
  in the list and trusted, a session of it whose prompt is typed once and whose
  page comes to its link, the same form sent twice, a chat in a folder of its own,
  and a session that ended resumed, each launch the phone's own;
- one response for each connection;
- the source gate: the same address inside a range only is closed before the
  handshake; so is another address this machine has, with its range listed, and
  served once it is listed by itself (left out, and said so, on a machine with
  no address of a private network but loopback);
- a 33rd connection is closed, and a place comes free;
- the body rule: 64 MiB closed after about 512 KiB with nothing answered and the
  service no bigger for it, at an address no handler is asked about too, a
  chunked POST and a refused method answered, one
  that never sends its body closed at the idle timeout, a client that drips a
  byte at a time at the total one;
- a taken port is said to be, and another address makes another certificate,
  which the first one's anchor refuses;
- after all of it, and switched off, the service holds no descriptor more than
  it did.

    python3 scripts/check_web_listener.py

Every port is one the kernel gave this run: other checks run on this machine at
the same time.
"""

import glob
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from html import escape

E2E = tempfile.mkdtemp(prefix="collins-web-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

IDLE_S, TOTAL_S = 2, 4

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CLAUDE_CREDENTIALS"] = f"{E2E}/credentials.json"  # there is none
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_WEB_DIR"] = f"{E2E}/web"
os.environ["COLLINS_WEB_IDLE_S"] = str(IDLE_S)
os.environ["COLLINS_WEB_TOTAL_S"] = str(TOTAL_S)
os.environ["COLLINS_LOG"] = "DEBUG"  # every request has a line: `check_log`
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_DATA_HOME"] = f"{E2E}/data"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["SHELL"] = "/bin/sh"
os.environ.pop("COLLINS_OPENSSL", None)

# The store: two sessions of a project whose name and whose words are hostile,
# one of another, and 31 more of a third.
NASTY = 'al pha <i>&"%2F'
FIRST = "Look <script>alert(1)</script> at \"this\" & 'that'"
PLAIN, SECOND, OTHER = (str(uuid.uuid4()) for _ in range(3))


def stage(session_id: str, project: str, prompt: str, minute: int) -> None:
    folder = f"{E2E}/projects/-w-{''.join(c if c.isalnum() else '-' for c in project)}"
    os.makedirs(folder, exist_ok=True)
    record = {
        "type": "user", "cwd": f"/w/{project}", "sessionId": session_id,
        "timestamp": f"2026-12-01T09:{minute:02d}:00.000Z", "message": {"role": "user", "content": prompt},
    }  # fmt: skip
    with open(f"{folder}/{session_id}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


stage(PLAIN, NASTY, FIRST, 2)
# What SECOND's agent sent: a report, a video longer than one part, an archive.
MOVIE = os.urandom(5 * 1024 * 1024)
SENT_FILES = {"a report.html": b"<script>1</script>", "clip.mp4": MOVIE, "é.zip": b"PK\0\1"}
os.makedirs(f"{E2E}/files")
for name, data in SENT_FILES.items():
    with open(f"{E2E}/files/{name}", "wb") as fh:
        fh.write(data)
stage(SECOND, NASTY, "The second", 1)
[sent_from] = glob.glob(f"{E2E}/projects/*/{SECOND}.jsonl")
with open(sent_from, "a", encoding="utf-8") as fh:
    call = {"type": "tool_use", "name": "SendUserFile", "id": "t",
            "input": {"files": [f"{E2E}/files/{name}" for name in SENT_FILES]}}  # fmt: skip
    fh.write(json.dumps({
        "type": "assistant", "cwd": "/w", "sessionId": SECOND, "timestamp": "2026-12-01T09:01:01.000Z",
        "message": {"role": "assistant", "content": [call]},
    }) + "\n")  # fmt: skip
stage(OTHER, "beta", "Of another project", 0)
for number in range(31):
    stage(str(uuid.uuid4()), "many", f"Number {number:02d}", number)
for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin"):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
os.makedirs(f"{E2E}/.claude")
with open(f"{E2E}/.claude/settings.json", "w", encoding="utf-8") as fh:
    fh.write('{"remoteControlAtStartup": false}')
# The stub CLI: an input box, the prompt pasted into it kept, and its transcript,
# which says that it is under Remote Control. On a resume it says that again.
BRIDGE = "0123456789abcdef"
SENT = f"{E2E}/sent"
with open(f"{E2E}/bin/claude", "w", encoding="utf-8") as fh:
    fh.write(f"""#!/usr/bin/env python3
import glob, json, os, re, sys, time, tty
if "--help" in sys.argv:
    print("  --session-id <uuid>")
if "agents" in sys.argv:
    print("[]")
if not os.isatty(0) or "--help" in sys.argv or "agents" in sys.argv:
    sys.exit(0)
tty.setraw(0)
sys.stdout.write("\\r\\x1b[K\\u276f\\u00a0")
sys.stdout.flush()
if "--resume" in sys.argv:
    [path] = glob.glob("{E2E}/projects/*/" + sys.argv[sys.argv.index("--resume") + 1] + ".jsonl")
else:
    typed = b""
    while b"\\x1b[201~" not in typed:
        typed += os.read(0, 1)
    prompt = re.search(rb"\\x1b\\[200~(.*)\\x1b\\[201~", typed, re.S)[1].decode()
    with open("{SENT}", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"prompt": prompt, "cwd": os.getcwd(), "argv": sys.argv[1:]}}) + "\\n")
    folder = "{E2E}/projects/" + re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
    os.makedirs(folder, exist_ok=True)
    sid = sys.argv[sys.argv.index("--session-id") + 1]
    path = folder + "/" + sid + ".jsonl"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({{
            "type": "user", "cwd": os.getcwd(), "sessionId": sid, "timestamp": "2026-12-01T10:00:00.000Z",
            "message": {{"role": "user", "content": prompt}},
        }}) + "\\n")
with open(path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"type": "bridge-session", "bridgeSessionId": "cse_{BRIDGE}"}}) + "\\n")
time.sleep(600)
""")
os.chmod(f"{E2E}/bin/claude", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import e2e_service  # noqa: E402
import web_client  # noqa: E402
from web_client import read_to_end  # noqa: E402

from collins import webauth, webcert  # noqa: E402
from collins.service import ptyserver, web, webattachments  # noqa: E402

LOOPBACK = "127.0.0.1"
ANCHOR = f"{E2E}/web/{webcert.ANCHOR_FILE}"
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LOG = f"{E2E}/service.log"
SECRETS: list[str] = []  # what no log may have
PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}")


def Phone(port, anchor=ANCHOR, **kw):  # noqa: N802
    return web_client.Phone(port, anchor, **kw)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((LOOPBACK, 0))
        return probe.getsockname()[1]


# -- the service ------------------------------------------------------------------------


class Service:
    def __init__(self) -> None:
        # The service has our stderr: a file while it starts, for `check_log`.
        ours = os.dup(2)
        with open(LOG, "wb") as fh:
            os.dup2(fh.fileno(), 2)
        try:
            self.link = e2e_service.harness_link("web-check")
        finally:
            os.dup2(ours, 2)
            os.close(ours)
        self.pid = self.link.call({"t": "service.status"})["pid"]

    def status(self) -> dict:
        return self.link.call({"t": "web.status"})

    def set(self, **settings) -> None:
        for key, value in settings.items():
            self.link.call({"t": "state.set", "key": "settings", "entry": key, "value": value})

    def wait(self, wanted, timeout: float = 15.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            status = self.status()
            if wanted(status) or time.monotonic() > deadline:
                return status
            time.sleep(0.05)

    def agents(self) -> list:
        """The ptys of the sessions there are."""
        asked = {"t": "debug.sandbox", "target": "core", "name": "agent_pty_sessions", "args": [True]}
        return list(self.link.call(asked)["value"])

    def ended(self) -> bool:
        """End every session there is; whether there was none."""
        ptys = self.agents()
        for pty in ptys:
            self.link.call({"t": "close", "pty": int(pty), "mode": "kill"})
        return not ptys

    def descriptors(self) -> int:
        return len(os.listdir(f"/proc/{self.pid}/fd"))

    def settled_descriptors(self, most: int) -> int:
        deadline = time.monotonic() + 5
        while self.descriptors() > most and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.descriptors()

    def told(self) -> list[str]:
        """The web interface's rows in the notification history, oldest first,
        as state.json has them."""
        with open(f"{E2E}/config/collins/state.json", encoding="utf-8") as fh:
            rows = json.load(fh).get("notifications", [])
        return [row["body"] for row in reversed(rows) if row["kind"] == "web"]

    def memory_mb(self) -> float:
        with open(f"/proc/{self.pid}/status", encoding="ascii") as fh:
            return int(re.search(r"VmRSS:\s+(\d+) kB", fh.read())[1]) / 1024


# -- the check ------------------------------------------------------------------------------


def other_own_address() -> str | None:
    """Another address of this machine's, in a private network: the one it
    would reach 192.0.2.1 from. Nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            address = probe.getsockname()[0]
        except OSError:
            return None
    if address.startswith("127.") or webauth.bind_allowed(address) is None:
        return None
    return address


def serve(service: Service) -> int:
    """Listening on loopback, on a port that was free; a port somebody took
    meanwhile is tried again with another."""
    for _attempt in range(5):
        port = free_port()
        service.set(web_enabled=False, web_bind=LOOPBACK, web_port=port, web_allowed_sources=LOOPBACK)
        service.set(web_enabled=True)
        status = service.wait(lambda s: s["listening"] or s["problem"])
        if status["listening"]:
            return port
    raise RuntimeError(f"no port to listen on: {status}")


def check_pages(service: Service, phone: web_client.Phone) -> None:
    status = service.status()
    check("it says where it listens", status["url"] == f"https://{LOOPBACK}:{phone.port}/", status)
    check("with nothing wrong", (status["problem"], status["detail"]) == ("", ""), status)
    code, headers, body = phone.get("/cert")
    check("/cert loads, the certificate checked against its authority alone", code == 200, code)
    check("its fingerprint is on the page", status["cert_sha256"].encode() in body)
    for name, value in web.HEADERS.items():
        check(f"with {name}", headers.get(name) == value, headers.get(name))
    with open(ANCHOR, encoding="ascii") as fh:
        der = webcert.der_from_pem(fh.read())
    code, headers, body = phone.get("/collins.crt")
    check("/collins.crt is what a phone trusts", code == 200 and body == der, code)
    check("as a file to install", headers.get("Content-Type") == "application/x-x509-ca-cert", headers)
    code, headers, body = phone.get("/collins.mobileconfig")
    check("/collins.mobileconfig carries it", code == 200 and b"com.apple.security.root" in body, code)
    code, headers, _body = phone.get("/static/app.css")
    check("the style sheet", code == 200 and headers.get("Content-Type", "").startswith("text/css"), code)
    code, headers, body = phone.get("/static/app.webmanifest")
    check("the manifest of an installed page", code == 200 and b'"standalone"' in body, code)
    code, headers, body = phone.get("/static/icon-192.png")
    check("the home screen's icon", code == 200 and body.startswith(b"\x89PNG"), code)
    code, headers, body = phone.get("/cert", headers={"Host": "elsewhere.example"})
    check("another name is misdirected", (code, body) == (421, b""), (code, body[:80]))
    check("and that answer has the headers too", headers.get("X-Frame-Options") == "DENY", headers.items())
    code, headers, _body = phone.request("HEAD", "/cert")
    check("HEAD is not served", code == 405 and headers.get("Allow") == "GET, POST", code)
    check("the certificate's directory is ours alone", os.stat(f"{E2E}/web").st_mode & 0o777 == 0o700)
    check("and its key", os.stat(f"{E2E}/web/{webcert.KEY_FILE}").st_mode & 0o777 == 0o600)


def check_pairing(service: Service, phone: web_client.Phone) -> None:
    for path in ("/", "/logout", "/p/thing", "/static/none.js", "/devices.json"):
        code, headers, body = phone.get(path)
        check(f"{path} is the pairing page's without a cookie",
              (code, headers.get("Location"), body) == (303, "/pair", b""), code)  # fmt: skip
    pair = service.link.call({"t": "web.pair"})
    code = pair["code"]
    SECRETS.append(code)
    url = f"{service.status()['url']}pair?code={code}"
    check("a code, in the address of its page", (pair["url"], pair["paused"]) == (url, 0), pair)
    check("good for ten minutes", 590 < pair["expires"] - time.time() < 601, pair["expires"])
    page = f"/pair?code={code}"
    for _ in range(3):
        status, _headers, body = phone.get(page)
        shown = f'name="code" value="{code}"'.encode()
        check("its page has the code in its form", status == 200 and shown in body, status)
    time.sleep(1)  # the rate limit is the source's

    form = {"code": code, "name": "Check\u202e <phone>"}
    ours = f"https://{phone.authority}"
    for label, headers in (
        ("another port of this address", {"Origin": f"https://{LOOPBACK}:{phone.port + 1}"}),
        ("a page that hides its origin", {"Origin": "null"}),
        ("plain HTTP", {"Origin": ours.replace("https", "http")}),
        ("another site", {"Sec-Fetch-Site": "cross-site"}),
    ):
        status, _headers, body = phone.post("/pair", form, page=page, headers=headers)
        check(f"a form from {label} is refused", (status, body) == (403, b""), status)
    status, _headers, _body = phone.post("/pair", form, browser=False)
    check("so is one from no browser at all", status == 403, status)
    check("and nobody is paired by any of them", service.status()["devices"] == [] and phone.cookies == {})

    status, headers, _body = phone.post("/pair", form, page=page)
    cookie = headers.get("Set-Cookie", "")
    SECRETS.extend(value.partition(".")[2] for value in phone.cookies.values())
    check("the code from its own page pairs", (status, headers.get("Location")) == (303, "/"), status)
    check("with a cookie for this host and port alone",
          cookie.startswith(f"__Host-collins_web_{phone.port}=")
          and all(word in cookie for word in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/"))
          and "Domain" not in cookie, cookie.partition("=")[0])  # fmt: skip
    status, _headers, body = phone.get("/", page=page)
    check("which lets it in", status == 200 and b"<h1>Collins Projects</h1>" in body, status)
    field = re.search(rb'name="csrf" value="([0-9a-f]{32})"', body)[1].decode()
    devices = service.status()["devices"]
    check("the device is listed, its name cleaned",
          [(d["name"], d["source"]) for d in devices] == [("Check <phone>", LOOPBACK)], devices)  # fmt: skip
    path = f"{E2E}/web/{webcert.DEVICES_FILE}"
    with open(path, encoding="utf-8") as fh:
        kept = fh.read()
    check("kept beside the certificate, ours alone", os.stat(path).st_mode & 0o777 == 0o600)
    check("without its token", SECRETS[-1] and SECRETS[-1] not in kept)
    told = service.told()
    line = "A device was paired with the web interface from 127.0.0.1: Check <phone>"
    check("and the person is told", told == [line], told)
    time.sleep(1)

    other = Phone(phone.port)
    status, _headers, body = other.post("/pair", form, page=page)
    check("the code is good once", status == 403 and b"That code is wrong" in body, status)
    check("and another phone is not let in", other.get("/")[0] == 303 and other.cookies == {})
    live = service.link.call({"t": "web.pair"})["code"]
    SECRETS.append(live)
    where = [phone.get(f"/pair?code={live}"), phone.post("/pair", {"code": live, "name": "again"})]
    where = [(status, headers.get("Location")) for status, headers, _body in where]
    check("a paired phone at the pairing page goes home", where == [(303, "/")] * 2, where)
    check("and is not paired again", len(service.status()["devices"]) == 1 and len(service.told()) == 1)
    check("a paired phone's unknown page is not found", phone.get("/nothing")[0] == 404)
    status, _headers, _body = phone.post("/logout", {"csrf": "0" * 32}, page="/")
    check("a form without the device's field is refused", status == 403, status)
    check("and does nothing", phone.get("/")[0] == 200)
    old = dict(phone.cookies)
    status, headers, _body = phone.post("/logout", {"csrf": field}, page="/")
    where = headers.get("Location")
    check("unpaired, it is back at the pairing page", (status, where) == (303, "/pair"), status)
    check("its cookie dropped and its device gone", phone.cookies == {} and service.status()["devices"] == [])
    phone.cookies.update(old)
    check("and the old cookie is no good any more", phone.get("/")[0] == 303)
    phone.cookies.clear()


def check_lists(service: Service, phone: web_client.Phone) -> None:
    """The pages of a paired phone, which is unpaired after."""
    code = service.link.call({"t": "web.pair"})["code"]
    SECRETS.append(code)
    phone.post("/pair", {"code": code, "name": "Reader"}, page=f"/pair?code={code}")
    SECRETS.extend(value.partition(".")[2] for value in phone.cookies.values())

    def get(path, **kw):
        time.sleep(0.06)  # the rate
        status, _headers, body = phone.get(path, **kw)
        return status, body.decode()

    deadline = time.monotonic() + 15
    while "/p/beta" not in get("/")[1] and time.monotonic() < deadline:
        time.sleep(0.2)  # the store's first scan
    status, home = get("/")
    addresses = re.findall(r'<a class="open pic" href="([^"]+)">', home)
    nasty = "/p/al%20pha%20%3Ci%3E%26%22%252F"
    check("the projects, each by its address", status == 200
          and addresses == ["/chats", nasty, "/p/beta", "/p/many"], addresses)  # fmt: skip
    check("a project's name is text", escape(NASTY) in home and "<i>" not in home)
    # By the managed file instead, on a machine that has one saying so.
    off = "Remote Control isn&#x27;t on at startup" in home or "managed settings" in home
    check("Remote Control is off in this run's own ~/.claude, which the page says", off)
    status, page = get(nasty, page="/")
    ids = re.findall(r'<a class="open" href="/s/([^"]+)">', page)
    check("a project's sessions, newest first", status == 200 and ids == [PLAIN, SECOND], (status, ids))
    check("a title is text", "Look &lt;script&gt;alert(1)" in page and "<script>" not in page, page)
    status, page = get(f"/s/{PLAIN}", page=nasty)
    quoted = f"<blockquote>{escape(FIRST)}</blockquote>"
    check("a session, its prompt text too", status == 200 and quoted in page, status)
    check("which leads back to its project", f'href="{nasty}"' in page)
    check_attachments(service, phone)
    first, second = get("/p/many")[1], get("/p/many?page=2")[1]
    check("thirty to a page", (first.count('<li class="item'), second.count('<li class="item')) == (30, 1))
    check("the newest on the first", "Number 30" in first and "Number 00" in second)
    for path in ("/p/nope", "/p/%2Fw%2Fbeta", "/p/%FF", "/p/..%2F..", "/p/%00", f"/s/{uuid.uuid4()}", "/s/x"):
        check(f"{path[:12]} is not found", get(path)[0] == 404)
    field = re.search(r'name="csrf" value="([0-9a-f]{32})"', home)[1]
    SECRETS.append(field)
    forms = (("/p/beta/new", "/p/beta"), ("/chats/new", "/chats"), ("/projects/new", "/projects/new"))
    for path, page in (*forms, (f"/s/{PLAIN}/resume", f"/s/{PLAIN}")):
        time.sleep(0.06)
        status, _headers, body = phone.post(path, {"csrf": field, "prompt": "x"}, browser=False)
        check(f"{path[:14]} is refused from no page of ours", (status, body) == (403, b""), status)
        status, _headers, _body = phone.post(path, {"csrf": "0" * 32}, page=page)
        check("and without the device's field", status == 403, status)
    phone.post("/logout", {"csrf": field}, page="/")
    check("unpaired again", phone.cookies == {} and service.status()["devices"] == [])
    time.sleep(1)  # the rate


def check_attachments(service: Service, phone: web_client.Phone) -> None:
    """Before `check_lists` unpairs the phone."""
    path = f"/s/{SECOND}/attachments"
    status, _headers, body = phone.get(path, page=f"/s/{SECOND}")
    page = body.decode()
    found = dict(re.findall(r'<li class="item"><a class="open" href="([^"?]+)[^>]*><span class="name">([^<]+)', page))
    found = {name: href for href, name in found.items()}
    check("a session's attachments", status == 200 and found.keys() == SENT_FILES.keys(), page)
    if found.keys() != SENT_FILES.keys():
        return
    code, headers, body = phone.get(found["a report.html"])
    check("a report is shown", (code, body) == (200, SENT_FILES["a report.html"]), code)
    policy = headers.get_all("Content-Security-Policy")
    check("in a sandbox", len(policy) == 1 and policy[0].endswith("sandbox allow-scripts"), policy)
    code, headers, body = phone.get(found["clip.mp4"])
    check("a video, whole", (code, body == MOVIE) == (200, True), code)
    code, headers, body = phone.get(found["clip.mp4"], headers={"Range": "bytes=100-"})
    said = headers.get("Content-Range")
    check("or by a part of what is asked for", code == 206 and body == MOVIE[100 : 100 + webattachments.PART_MAX]
          and said == f"bytes 100-{99 + len(body)}/{len(MOVIE)}", (code, said, len(body)))  # fmt: skip
    code, headers, body = phone.get(found["é.zip"])
    check("an archive is downloaded by its name", (code, body) == (200, SENT_FILES["é.zip"])
          and headers["Content-Disposition"].endswith("filename*=UTF-8''%C3%A9.zip"), headers.items())  # fmt: skip
    cookie = "; ".join(f"{name}={value}" for name, value in phone.cookies.items())
    for _ in range(12):  # more than may be read at once: none is left counted
        with phone.connect() as conn:
            request = f"GET {found['clip.mp4']} HTTP/1.1\r\nHost: {phone.authority}\r\nCookie: {cookie}\r\n\r\n"
            conn.sendall(request.encode())
        time.sleep(0.06)
    time.sleep(0.5)
    code, _headers, body = phone.get(found["clip.mp4"])
    check("phones that went away hold nothing up", (code, len(body)) == (200, len(MOVIE)), code)


def check_starts(service: Service, phone: web_client.Phone) -> None:
    """What the paired phone starts, each over the page it is on."""
    code = service.link.call({"t": "web.pair"})["code"]
    SECRETS.append(code)
    phone.post("/pair", {"code": code, "name": "Starter"}, page=f"/pair?code={code}")
    SECRETS.extend(value.partition(".")[2] for value in phone.cookies.values())

    def get(path):
        time.sleep(0.06)
        status, _headers, body = phone.get(path)
        return status, body.decode()

    def send(page, action="", **fields):
        """The form at *page*, as a browser sends it with *fields* filled in."""
        _status, html = get(page)
        form = html[html.index(f'action="{action or page}"'):]
        form = form[: form.index("</form>")]
        hidden = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', form))
        time.sleep(0.06)
        return post(action or page, {**hidden, **fields}, page)

    def post(path, fields, page):
        status, headers, body = phone.post(path, fields, page=page)
        return status, headers.get("Location") or "", body.decode(), fields

    def sent() -> list[dict]:
        if not os.path.exists(SENT):
            return []
        with open(SENT, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh]

    def until(ready, timeout: float = 20.0):
        deadline = time.monotonic() + timeout
        while not (found := ready()) and time.monotonic() < deadline:
            time.sleep(0.2)
        return found

    link = f"https://claude.ai/code/session_{BRIDGE}"
    work = f"{E2E}/work shop"
    os.mkdir(work)
    icon = b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:red" width="9" height="9"/></svg>'
    with open(f"{work}/project-icon.svg", "wb") as fh:
        fh.write(icon)
    status, _where, page, _form = send("/projects/new", path=f"{E2E}/nowhere")
    check("a folder that is not there is no project", status == 422 and "nowhere" in page, status)
    status, where, _page, _form = send("/projects/new", path=work)
    here = "/p/work%20shop"
    check("a project is added", (status, where) == (303, here) and get(here)[0] == 200, (status, where))
    # Its icon is read on a thread, so a page after the first has it.
    src = until(lambda: re.search(r'<h1><img class="icon" src="([^"]*)"', get(here)[1]))
    check("a project's icon is over its page", bool(src), get(here)[1][:600])
    if src:
        check("and on the list", f'src="{src[1]}"' in get("/")[1])
        status, headers, body = phone.get(src[1])
        policy = headers.get("Content-Security-Policy", "")
        check("which is the file, as a picture",
              (status, headers.get("Content-Type"), body) == (200, "image/svg+xml", icon), (status, body))  # fmt: skip
        kept = "immutable" in headers.get("Cache-Control", "")
        check("that can run nothing, and is kept", "sandbox" in policy and "script" not in policy and kept)
    SECRETS.append("Just asking")  # nor are the words of a prompt
    prompt = "Build <b>it</b>\r\nand $(date) \u201cmore\u201d"
    status, _where, page, _form = send(here, f"{here}/new", prompt=prompt)
    check("nothing starts in a folder nobody trusts", status == 422 and "Trust this folder" in page, status)
    check("and the prompt is still in the form", "Build &lt;b&gt;it&lt;/b&gt;" in page and sent() == [])
    # It is a draft by now, and that page is the form of it.
    draft = re.search(r'name="draft" value="(draft-\w+)"', page)
    drafts = service.link.call({"t": "state.get", "key": "new_chat_drafts"})["value"]
    check("and kept", draft and list(drafts) == [draft[1]], (draft, drafts))
    wanted = {"model": "opus", "effort": "high", "trust": "1"}
    status, launch, _page, form = send(f"{here}?draft={draft[1]}", f"{here}/new", prompt=prompt, **wanted)
    started = status == 303 and re.fullmatch(r"/launch/[0-9a-f]{16}", launch)
    check("trusted, it starts", started, (status, launch))
    status, page = get(launch)
    check("with a page that looks again", status == 200 and 'http-equiv="refresh"' in page, page)
    again = post(f"{here}/new", form, here)
    check("a second tap is the same one", again[:2] == (303, launch), again[:2])
    page = until(lambda: link in (page := get(launch)[1]) and page)
    check("which comes to its link, and no longer looks", page and "http-equiv" not in page, get(launch)[1])
    [one] = sent() or [{}]
    typed = prompt.replace("\r\n", "\n")
    check("its prompt typed once, as it was written", one.get("prompt") == typed, sent())
    argv = one.get("argv", [])
    check("where and as it was asked", one.get("cwd") == work and "opus" in argv and "high" in argv, one)
    drafts = service.link.call({"t": "state.get", "key": "new_chat_drafts"})["value"]
    check("no draft is left of it", not drafts, drafts)
    ids = until(lambda: re.findall(r'href="/s/([^"]+)"', get(here)[1]))
    check("the project lists it", len(ids or []) == 1 and link in get(f"/s/{ids[0]}")[1], ids)
    cookies, phone.cookies = phone.cookies, {}
    check("nobody else's page", get(launch)[0] == 303)
    phone.cookies = cookies

    check_draft(service, phone, get, send, until, here, work)

    status, launch, _page, _form = send("/chats?new=1", "/chats/new", prompt="Just asking")
    check("a chat starts", status == 303 and until(lambda: link in get(launch)[1]), (status, get(launch)[1]))
    folders = [f"{E2E}/chats/{name}" for name in os.listdir(f"{E2E}/chats")]
    check("in a folder made for it", folders == [sent()[-1]["cwd"]], (folders, sent()[-1]))
    listed = until(lambda: re.findall(r'href="/s/([^"]+)"', get("/chats")[1]))
    check("and is one of the chats", len(listed or []) == 1 and "/chats" in get(f"/s/{listed[0]}")[1], listed)

    if 'name="sandboxed"' in get(here)[1]:
        # Bubblewrap works here, and refuses this check's own tree: /tmp is in
        # every box. (That a box is made is scripts/check_sandbox_launch.py's.)
        before, running = len(sent()), len(service.agents())
        status, launch, _page, _form = send(f"{here}?new=1", f"{here}/new", prompt="In a box", sandboxed="1")
        page = get(launch)[1]
        check("one that gets no sandbox is not started", "so it was not started" in page, (status, page))
        drafts = service.link.call({"t": "state.get", "key": "new_chat_drafts"})["value"]
        kept = [(draft["text"], draft["sandbox"]) for draft in drafts.values()]
        check("its prompt a draft", kept == [("In a box", True)], drafts)
        time.sleep(1)
        check("and nothing typed into it", len(sent()) == before, sent())
        check("nor is it there", until(lambda: len(service.agents()) == running, 5), service.agents())
    typed = len(sent())

    status, where, _page, _form = post(f"/s/{ids[0]}/resume", {"csrf": form["csrf"]}, f"/s/{ids[0]}")
    check("a running session is not resumed", (status, where) == (303, f"/s/{ids[0]}"), (status, where))

    check("they end", until(service.ended))
    until(lambda: "/resume" in get(f"/s/{ids[0]}")[1])
    status, launch, _page, _form = send(f"/s/{ids[0]}", f"/s/{ids[0]}/resume")
    check("one that ended is resumed", status == 303 and launch.startswith("/launch/"), (status, launch))
    check("and has its link", until(lambda: link in get(launch)[1]), get(launch)[1])
    check("with nothing typed into it", len(sent()) == typed)
    until(service.ended)

    # One that was sandboxed: this check's tree is in /tmp, which every box has,
    # so there is no box for it to come back into, with bubblewrap or without.
    box = uuid.uuid4().hex
    settle = {"target": "host", "name": "settle_box", "args": [ids[0], box, work, False]}
    service.link.call({"t": "debug.sandbox", **settle})
    until(lambda: "/resume" in get(f"/s/{ids[0]}")[1])
    status, launch, _page, _form = send(f"/s/{ids[0]}", f"/s/{ids[0]}/resume")
    check("a sandboxed one is not resumed without", "so it was not resumed" in get(launch)[1], get(launch)[1])
    check("and its pty is closed", until(lambda: not service.agents(), 5), service.agents())
    boxes = service.link.call({"t": "state.get", "key": "sandboxed_sessions"})["value"]
    check("it is sandboxed still, in the same box", boxes.get(ids[0]) == box, boxes)
    phone.post("/logout", {"csrf": form["csrf"]}, page="/")
    time.sleep(1)  # the rate


def check_draft(service: Service, phone: web_client.Phone, get, send, until, here: str, work: str) -> None:
    """One is saved as the page's script does, opened, and started."""
    prompt = "Write <b>it</b> down\n\u201cfirst\u201d"
    SECRETS.append("Write <b>it</b> down")
    _status, html = get(f"{here}?new=1")  # something runs there
    hidden = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', html))
    page = hidden["once"]

    def save(**said):
        body = {"project": "work shop", "draft": "", "base": "", "page": page, "text": prompt, **said}
        headers = {"Content-Type": "application/json", "X-Collins-CSRF": hidden["csrf"]}
        time.sleep(0.06)
        status, _headers, answer = phone.request(
            "POST", "/drafts/save", json.dumps(body).encode(), headers=headers, page=here, fetch=True
        )
        return status, json.loads(answer or b"{}")

    def on_disk():
        with open(f"{os.environ['XDG_CONFIG_HOME']}/collins/state.json", encoding="utf-8") as fh:
            return json.load(fh).get("new_chat_drafts") or {}

    status, first = save(text="Write", seq=1)
    status, said = save(seq=2, sandbox=False)  # whose page has not heard of the first
    check("a script saves a draft", status == 200 and said.get("draft") == first.get("draft"), (status, said))
    drafts = on_disk()
    record = drafts.get(said["draft"]) or {}
    shape = {"cwd": work, "provider": "claude", "text": prompt, "sandbox": False, "web": True}
    kept = {name: value for name, value in record.items() if name != "created"}
    check("it is on disk, as a window writes one", len(drafts) == 1 and kept == shape, drafts)
    status, headers, _body = phone.request(
        "POST", "/drafts/save", b"{}", headers={"Content-Type": "application/json", "X-Collins-CSRF": "x"},
        page=here, fetch=True,
    )  # fmt: skip
    check("not for a page that is not this device's", status == 403 and on_disk() == drafts, status)
    opened = f"{here}?draft={said['draft']}"
    page = get(here)[1]
    check("the project lists it", opened in page and "Write &lt;b&gt;it&lt;/b&gt; down" in page, page)
    page = get(opened)[1]
    check("it opens in the form", "\u201cfirst\u201d</textarea>" in page and said["base"] in page)
    status, launch, _page, _form = send(opened, f"{here}/new", prompt=prompt.replace("\n", "\r\n"))
    check("it is started", status == 303 and launch.startswith("/launch/"), (status, launch))
    check("and is gone", on_disk() == {}, on_disk())
    check("into a session", until(lambda: "claude.ai/code/" in get(launch)[1]), get(launch)[1])


def program(*args: str, **extra: str) -> subprocess.CompletedProcess:
    env = {name: value for name, value in os.environ.items() if name != "NO_COLOR"}
    return subprocess.run(
        [sys.executable, "-m", "collins.service.main", *args],
        cwd=ROOT,
        env={**env, "COLLINS_LOG": "WARNING", **extra},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def check_command(service: Service) -> None:
    done = program("--web-pair")
    match = re.search(r"pair\?code=(\S+)", done.stdout)
    check("--web-pair prints a code and its address", done.returncode == 0 and match, done.stderr)
    if not match:
        return
    SECRETS.append(match[1])
    check("with the fingerprint to compare", service.status()["cert_sha256"] in done.stdout)
    check("and the QR code of the address, its colours named",
          "\x1b[38;5;16;48;5;231m" in done.stdout and "█" in done.stdout)  # fmt: skip
    plain = program("--web-pair", NO_COLOR="1")
    SECRETS.append(re.search(r"pair\?code=(\S+)", plain.stdout)[1])
    check("without colours under NO_COLOR", "\x1b" not in plain.stdout and "dark terminal" in plain.stdout)


def check_revoking(service: Service, phone: web_client.Phone) -> None:
    """Two phones: one put out by the command, both through a renewal, and the
    rest put out. Another is left paired, for `check_unsaved`."""
    other = Phone(phone.port)
    for who, name in ((phone, "Mine"), (other, "It's \u202e\x1b[2J<b>")):
        time.sleep(1)  # the rate
        code = service.link.call({"t": "web.pair"})["code"]
        SECRETS.append(code)
        who.post("/pair", {"code": code, "name": name}, page=f"/pair?code={code}")
        SECRETS.extend(value.partition(".")[2] for value in who.cookies.values())
    ids = {device["name"]: device["id"] for device in service.status()["devices"]}
    listed = program("--web-devices")
    lines = listed.stdout.splitlines()
    check("--web-devices lists both, and nothing a terminal acts on",
          listed.returncode == 0 and len(lines) == 2 and all("from 127.0.0.1" in line for line in lines)
          and f"{ids['Mine']}  'Mine'" in listed.stdout and "\"It's [2J<b>\"" in listed.stdout
          and "\x1b" not in listed.stdout, listed)  # fmt: skip
    done = program("--web-unpair", ids["Mine"])
    check("--web-unpair puts one out", (done.returncode, done.stdout) == (0, "unpaired: 1\n"), done)
    status, headers, _body = phone.get("/", page="/p/beta")
    check("at its next request", (status, headers.get("Location")) == (303, "/pair"), status)
    check("and not the other", other.get("/")[0] == 200)
    done = program("--web-unpair", ids["Mine"])
    check("one that is not there is said to be", done.returncode == 1 and "No such device" in done.stderr, done)

    before = service.status()
    service.link.call({"t": "web.renew-cert"})
    after = service.wait(lambda s: s["cert_sha256"] != before["cert_sha256"])
    check("a renewal serves another certificate, on the same address",
          after["cert_sha256"] != before["cert_sha256"] and after["url"] == before["url"] and not after["problem"],
          after)  # fmt: skip
    check("and says that it changed", after.get("cert_replaced", 0) > 0, after)
    refused = other.refused()
    check("which a phone does not trust yet", refused.startswith("certificate"), refused)
    again = Phone(phone.port)
    again.cookies.update(other.cookies)
    check("and once it does it is still paired", again.get("/")[0] == 200)
    done = program("--web-unpair", "all")
    check("--web-unpair all puts out the rest", (done.returncode, done.stdout) == (0, "unpaired: 1\n"), done)
    listed = program("--web-devices").stdout
    check("and nobody is paired", again.get("/")[0] == 303 and listed == "no phone is paired\n", listed)
    phone.cookies.clear()
    phone.context = again.context  # this one trusts the new certificate too
    again.cookies.clear()
    code = service.link.call({"t": "web.pair"})["code"]
    SECRETS.append(code)
    again.post("/pair", {"code": code, "name": "Lost"}, page=f"/pair?code={code}")
    SECRETS.extend(value.partition(".")[2] for value in again.cookies.values())
    time.sleep(1)  # the rate


def check_lock(service: Service, phone: web_client.Phone) -> None:
    good = service.link.call({"t": "web.pair"})["code"]
    SECRETS.append(good)
    before = len(service.told())
    wrong = "0000-0000" if good != "0000-0000" else "1111-1111"
    # `check_pairing` sent the first, a code that was used.
    pages = [phone.post("/pair", {"code": wrong, "name": ""})[2] for _ in range(9)]
    check("ten wrong codes pause pairing", [b"paused" in page for page in pages] == [False] * 8 + [True])
    status, _headers, body = phone.post("/pair", {"code": good, "name": ""})
    check("for a right one too", status == 403 and b"paused" in body and phone.cookies == {}, status)
    phone.post("/pair", {"code": wrong, "name": ""})
    told = service.told()[before:]
    line = "Pairing with the web interface is paused: 10 wrong codes, the last from 127.0.0.1"
    check("which the person is told once", told == [line], told)
    paused = service.link.call({"t": "web.pair"})["paused"]
    check("and web.pair says for how long", 590 < paused <= 600, paused)
    check("as --web-pair does", "pairing is paused for 10 more minutes" in program("--web-pair").stdout)
    time.sleep(1)  # the rate


def check_log() -> None:
    with open(LOG, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    check("the service logged its requests", "web: 'POST' '/pair' 303" in text)
    said = [name for name in ("code=", "Referer", "csrf", "__Host-") if name in text]
    check("and no query, header or field of one", said == [], said)
    check("nor a code or a token", len(SECRETS) >= 4 and not any(secret in text for secret in SECRETS))


def check_plain_http(phone: web_client.Phone) -> None:
    with phone.plain() as conn:
        conn.sendall(phone.head("GET", "/cert"))
        data, _closed = read_to_end(conn)
    check("plain HTTP is answered with none", b"HTTP/" not in data, data[:60])


def check_garbage(phone: web_client.Phone) -> None:
    """What libsoup answers with no handler asked."""
    with phone.connect() as conn:
        conn.sendall(b"what is this\r\n\r\n")
        data, closed = read_to_end(conn)
    check("a request it cannot read ends the connection", closed, data[:80])
    if data:
        policy = b"Content-Security-Policy: default-src 'none'"
        check("with the headers of every response", policy in data, data)


def check_one_response(phone: web_client.Phone) -> None:
    with phone.connect() as conn:
        head = phone.head("GET", "/static/app.css", "Connection: keep-alive")
        conn.sendall(head)
        first, closed = read_to_end(conn)
        check("one response, and the connection is closed", closed and first.count(b"HTTP/1.1 200") == 1)
        try:
            conn.sendall(head)
            second, _closed = read_to_end(conn)
        except OSError:
            second = b""
    check("a second request finds it closed", second == b"", second[:60])


def check_sources(service: Service, phone: web_client.Phone) -> None:
    service.set(web_allowed_sources="127.0.0.0/8")
    check("the machine itself inside a range is closed before the handshake",
          phone.refused().startswith("closed"), phone.refused())  # fmt: skip
    service.set(web_allowed_sources="")
    check("nobody is let in with no list", phone.refused().startswith("closed"), phone.refused())
    check("and it says so", service.status()["problem"] == "no-sources", service.status())
    own = other_own_address()
    if own is None:
        print("skip  another address of this machine: it has none of a private network")
    else:
        # Bound to an address that is not loopback, to a listener that is: the
        # case a sandboxed program would use. Its /24 holds the address.
        mine = Phone(phone.port, source=own)
        service.set(web_allowed_sources=f"{own}/24 {LOOPBACK}")
        check("another address of this machine is closed inside its range",
              mine.refused().startswith("closed"), mine.refused())  # fmt: skip
        service.set(web_allowed_sources=f"{own}/32")
        try:
            code = mine.get("/cert")[0]
        except OSError as err:
            code = err
        check("and served listed by itself", code == 200, code)
        check("which lets nobody else in", phone.refused().startswith("closed"), phone.refused())
    service.set(web_allowed_sources=LOOPBACK)
    check("back on the list, it is served", phone.get("/cert")[0] == 200)


def check_cap(phone: web_client.Phone) -> None:
    began = time.monotonic()
    held = [phone.plain() for _ in range(web.CONNECTIONS_MAX)]
    took = time.monotonic() - began
    check("32 connections at once are taken at once", took < 0.8, took)
    try:
        time.sleep(0.3)
        with phone.plain() as late:
            late.settimeout(1)
            data, closed = read_to_end(late)
        check("a 33rd connection is closed", closed and not data, (data, closed))
        # The first, whose handshake a thread is on: one still waiting for a
        # thread is not known to have gone.
        held.pop(0).close()
        time.sleep(0.2)
        check("and a place comes free", phone.refused() == "", phone.refused())
    finally:
        for conn in held:
            conn.close()


def check_long_body(service: Service, phone: web_client.Phone, path: str) -> None:
    before = service.memory_mb()
    size = 64 * 1024 * 1024
    with phone.connect() as conn:
        conn.sendall(phone.head("POST", path, f"Content-Length: {size}"))
        sent, block = 0, b"x" * 65536
        try:
            while sent < size:
                conn.sendall(block)
                sent += len(block)
        except OSError:
            pass
        data, closed = read_to_end(conn)
    grown = service.memory_mb() - before
    check(f"64 MiB of body to {path} is cut off", closed and sent < size, f"{sent} bytes sent")
    check("with no answer", data == b"", data[:60])
    check("and the service has not grown by it", grown < 16, f"{grown:.1f} MiB")


def check_bodies(service: Service, phone: web_client.Phone) -> None:
    check_long_body(service, phone, "/pair")
    # A query that is no UTF-8 cannot be handed to a handler: libsoup answers.
    check_long_body(service, phone, "/pair?x=%FF")
    code, headers, body = phone.get("/cert?x=%FF")
    check("one with no body gets a bare error, with the headers",
          (code, body, headers.get("X-Frame-Options")) == (500, b"", "DENY"), (code, body[:80]))  # fmt: skip

    with phone.connect() as conn:
        chunk = b"1000\r\n" + b"x" * 4096 + b"\r\n"
        conn.sendall(phone.head("POST", "/pair", "Transfer-Encoding: chunked"))
        conn.sendall(chunk * 16 + b"0\r\n\r\n")
        data, _closed = read_to_end(conn)
    check("a chunked POST is told it needs a length", data.startswith(b"HTTP/1.1 411"), data[:60])
    code, _headers, _body = phone.request("POST", "/pair", body=b"x" * 100)
    check("a POST of 100 bytes that are no form is answered", code == 400, code)
    code, _headers, _body = phone.request("PUT", "/pair", body=b"x" * 1000)
    check("a refused method with a body is answered", code == 405, code)
    code, _headers, _body = phone.get("/cert", body=b"x" * 1024)
    check("a GET that carries a body is answered", code == 200, code)

    with phone.connect() as conn:
        conn.sendall(phone.head("POST", "/pair", f"Content-Length: {5 * 1024 * 1024}"))
        began = time.monotonic()
        data, closed = read_to_end(conn)
        took = time.monotonic() - began
    check("a body that never comes is closed at the idle timeout",
          closed and data == b"" and IDLE_S - 0.5 < took < IDLE_S + 3, (closed, data[:60], took))  # fmt: skip


def check_drip(phone: web_client.Phone) -> None:
    """A byte a second never trips the idle timeout."""
    with phone.connect() as conn:
        conn.settimeout(1)
        conn.sendall(b"GET /cert HTTP/1.1\r\nX-Slow: ")
        began = time.monotonic()
        closed = False
        while not closed and time.monotonic() - began < TOTAL_S * 5:
            try:
                conn.sendall(b"x")
                closed = conn.recv(1) == b""
            except TimeoutError:
                continue
            except OSError:
                closed = True
        took = time.monotonic() - began
    # The sweep looks every TOTAL_S, so at the latest at its second look.
    check("a client that drips is closed at the total time",
          closed and IDLE_S + 1 < took < 2 * TOTAL_S + 2, (closed, took))  # fmt: skip


def check_taken_port(service: Service) -> None:
    with socket.socket() as holder:
        holder.bind((LOOPBACK, 0))
        holder.listen(1)
        service.set(web_port=holder.getsockname()[1])
        status = service.wait(lambda s: s["problem"])
    check("a port that is taken is said to be", status["problem"] == "listen" and status["detail"], status)
    check("and nothing listens", not status["listening"] and status["url"] == "", status)


def check_another_address(service: Service) -> None:
    old = f"{E2E}/old.pem"
    shutil.copy(ANCHOR, old)
    before = service.status()["cert_sha256"]
    port = free_port()
    service.set(web_bind="127.0.0.2", web_port=port)
    status = service.wait(lambda s: s["listening"] and "127.0.0.2" in s["url"])
    check("another address is listened on", status["url"] == f"https://127.0.0.2:{port}/", status)
    check("with another certificate", status["cert_sha256"] not in ("", before), status)
    check("and it says when it took the old one's place", status.get("cert_replaced", 0) > 0, status)
    check("which the new one's anchor accepts", Phone(port, host="127.0.0.2").get("/cert")[0] == 200)
    refused = Phone(port, anchor=old, host="127.0.0.2").refused()
    check("and the old one's refuses", refused.startswith("certificate"), refused)


def check_every_address(service: Service) -> None:
    """On `*`, with everybody let in: each address answers by its own name, and
    the machine itself is still nobody."""
    port = free_port()
    service.set(web_bind="*", web_port=port, web_allowed_sources="*")
    status = service.wait(lambda s: s["listening"] and s["url"].endswith(f":{port}/"))
    shown = status["url"]
    check("on every address, one is shown", "0.0.0.0" not in shown and "[::]" not in shown, status)
    refused = Phone(port).refused()
    check("a star does not let the machine itself in", refused.startswith("closed"), refused)
    service.set(web_allowed_sources=f"* {LOOPBACK}")
    check("listed by itself it is let in", Phone(port).get("/cert")[0] == 200)
    own = other_own_address()
    if own is None:
        print("skip  every address: this machine has no other of a private network")
    else:
        service.set(web_allowed_sources=f"* {own}")
        check("and its other address answers, in the same certificate",
              Phone(port, host=own, source=own).get("/cert")[0] == 200)  # fmt: skip
    service.set(web_bind="127.0.0.2", web_allowed_sources=LOOPBACK)
    service.wait(lambda s: s["listening"] and "127.0.0.2" in s["url"])


def check_off(service: Service, descriptors: int) -> None:
    port = int(service.status()["url"].rstrip("/").rsplit(":", 1)[1])
    service.set(web_enabled=False)
    status = service.status()
    check("switched off, it says so", (status["enabled"], status["listening"]) == (False, False), status)
    refused = Phone(port, host="127.0.0.2").refused()
    check("and nothing answers", "ConnectionRefused" in refused, refused)
    now = service.settled_descriptors(descriptors)
    check("no descriptor is left of any of it", now <= descriptors, f"{descriptors} before, {now} now")


def check_unsaved(service: Service) -> None:
    """A revoke that cannot be written, with the interface off, and then the
    end of the service: the next one lets nobody in. The last of the checks."""
    path = f"{E2E}/web/{webcert.DEVICES_FILE}"
    [lost] = service.status()["devices"]
    os.mkdir(f"{path}.tmp")  # what is in the way of every write, and not of a removal
    done = program("--web-unpair", lost["id"])
    check("a revoke that cannot be saved is said to be",
          done.returncode == 1 and "Unpaired, but that is not saved yet" in done.stderr
          and "revoke again." in done.stderr, done)  # fmt: skip
    status = service.status()
    check("the phone is out", status["devices"] == [] and status["devices_unsaved"], status)
    with open(path, encoding="utf-8") as fh:
        check("and still on disk", list(json.load(fh)) == [lost["id"]])
    listed = program("--web-devices").stdout
    check("as --web-devices says", listed == "no phone is paired\nA revoke is not saved yet\n", listed)
    os.kill(service.pid, signal.SIGTERM)
    gone = e2e_service.wait_until(lambda: not os.path.exists(path), 15.0)
    check("a stop takes the list of phones with it", gone)
    with open(LOG, encoding="utf-8", errors="replace") as fh:
        check("and logs that", "every phone has to be paired again" in fh.read())


def main() -> int:
    service = Service()
    status = service.status()
    check("off, until somebody switches it on", not status["enabled"] and not status["listening"], status)
    check("with nothing made for it", not os.path.exists(f"{E2E}/web"))
    # Once on and off, so that what a first listener makes for good is made, and
    # what a first session does: the keeper is asked about it on a connection
    # that then stays (`PtyServer._on_kept_poll`), once it has lived a moment.
    port = serve(service)
    Phone(port).get("/cert")
    service.set(web_enabled=False)
    service.link.call({"t": "spawn", "kind": "agent", "cwd": E2E, "cols": 120, "rows": 40})
    time.sleep(2 * ptyserver.KEPT_POLL_MS / 1000)
    while not service.ended():
        time.sleep(0.2)
    time.sleep(0.5)
    descriptors = service.descriptors()

    phone = Phone(serve(service))
    check_pages(service, phone)
    check_pairing(service, phone)
    check_lists(service, phone)
    check_starts(service, phone)
    check_command(service)
    check_revoking(service, phone)
    check_lock(service, phone)
    check_plain_http(phone)
    check_garbage(phone)
    check_one_response(phone)
    check_sources(service, phone)
    time.sleep(1)  # the rate limit is the source's, and most of this check is one
    check_cap(phone)
    check_bodies(service, phone)
    check_drip(phone)
    check_taken_port(service)
    check_another_address(service)
    check_every_address(service)
    check_off(service, descriptors)
    check_log()
    check_unsaved(service)
    if FAILED:
        with open(LOG, encoding="utf-8", errors="replace") as fh:
            print("".join(line for line in fh if " DEBUG " not in line), file=sys.stderr)
    print(f"{PASSED} ok, {FAILED} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        e2e_service.clear_scratch(E2E)
    sys.exit(code)
