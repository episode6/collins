#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for the web interface's listener (collins/service/web.py)
over real sockets: no window, a scratch service and Python's `ssl` as the phone.

The service makes its own certificate, and the check trusts that one alone, as
a phone does. On loopback, with this check's address on the list by itself:

- `/cert`, the two files and the CSS, each with the headers of every response;
- one response for each connection;
- the source gate: the same address inside a range only is closed before the
  handshake; so is another address this machine has, with its range listed, and
  served once it is listed by itself (left out, and said so, on a machine with
  no address of a private network but loopback);
- a 33rd connection is closed, and a place comes free;
- the body rule: 64 MiB closed after about 128 KiB with nothing answered and the
  service no bigger for it, a chunked POST and a refused method answered, one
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

import http.client
import os
import re
import shutil
import socket
import ssl
import sys
import tempfile
import time

E2E = tempfile.mkdtemp(prefix="collins-web-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

IDLE_S, TOTAL_S = 2, 4

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_WEB_DIR"] = f"{E2E}/web"
os.environ["COLLINS_WEB_IDLE_S"] = str(IDLE_S)
os.environ["COLLINS_WEB_TOTAL_S"] = str(TOTAL_S)
os.environ["COLLINS_LOG"] = "INFO"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_DATA_HOME"] = f"{E2E}/data"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["SHELL"] = "/bin/sh"
os.environ.pop("COLLINS_OPENSSL", None)

for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin"):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/bin/claude", "w", encoding="utf-8") as fh:
    fh.write("#!/bin/sh\nexit 0\n")
os.chmod(f"{E2E}/bin/claude", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import e2e_service  # noqa: E402

from collins import webauth, webcert  # noqa: E402
from collins.service import web  # noqa: E402

LOOPBACK = "127.0.0.1"
CERT = f"{E2E}/web/{webcert.CERT_FILE}"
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


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((LOOPBACK, 0))
        return probe.getsockname()[1]


# -- the service ------------------------------------------------------------------------


class Service:
    def __init__(self) -> None:
        self.link = e2e_service.harness_link("web-check")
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

    def descriptors(self) -> int:
        return len(os.listdir(f"/proc/{self.pid}/fd"))

    def settled_descriptors(self, most: int) -> int:
        deadline = time.monotonic() + 5
        while self.descriptors() > most and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.descriptors()

    def memory_mb(self) -> float:
        with open(f"/proc/{self.pid}/status", encoding="ascii") as fh:
            return int(re.search(r"VmRSS:\s+(\d+) kB", fh.read())[1]) / 1024


# -- the phone ----------------------------------------------------------------------------


class Phone:
    """A client that trusts one certificate and nothing else."""

    def __init__(self, port: int, anchor=CERT, host=LOOPBACK, source: str | None = None) -> None:
        self.host, self.port, self.source = host, port, source
        self.context = ssl.create_default_context(cafile=anchor)

    def plain(self) -> socket.socket:
        source = (self.source, 0) if self.source else None
        return socket.create_connection((self.host, self.port), timeout=10, source_address=source)

    def connect(self) -> ssl.SSLSocket:
        raw = self.plain()
        try:
            return self.context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise

    def get(self, path: str, method: str = "GET", body: bytes | None = None, headers: dict | None = None):
        connection = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=10)
        connection.sock = self.connect()
        try:
            connection.request(method, path, body=body, headers=headers or {})
            answer = connection.getresponse()
            return answer.status, answer.headers, answer.read()
        finally:
            connection.close()

    def refused(self) -> str:
        """How the handshake ended: "" for one that did not fail."""
        try:
            self.connect().close()
        except ssl.SSLCertVerificationError as err:
            return f"certificate: {err.verify_message}"
        except (ssl.SSLError, OSError) as err:
            return f"closed: {err!r}"
        return ""

    def request_head(self, *lines: str) -> bytes:
        return "\r\n".join([*lines, f"Host: {self.host}:{self.port}", "", ""]).encode()


def read_to_end(conn: socket.socket) -> tuple[bytes, bool]:
    """What came, and whether the other end closed (rather than our own
    timeout): a reset is a close."""
    data = b""
    try:
        while chunk := conn.recv(65536):
            data += chunk
    except TimeoutError:
        return data, False
    except OSError:
        pass
    return data, True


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


def check_pages(service: Service, phone: Phone) -> None:
    status = service.status()
    check("it says where it listens", status["url"] == f"https://{LOOPBACK}:{phone.port}/", status)
    check("with nothing wrong", (status["problem"], status["detail"]) == ("", ""), status)
    code, headers, body = phone.get("/cert")
    check("/cert loads, the certificate checked against itself alone", code == 200, code)
    check("its fingerprint is on the page", status["cert_sha256"].encode() in body)
    for name, value in web.HEADERS.items():
        check(f"with {name}", headers.get(name) == value, headers.get(name))
    with open(CERT, encoding="ascii") as fh:
        der = webcert.der_from_pem(fh.read())
    code, headers, body = phone.get("/collins.crt")
    check("/collins.crt is the certificate", code == 200 and body == der, code)
    check("as a file to install", headers.get("Content-Type") == "application/x-x509-ca-cert", headers)
    code, headers, body = phone.get("/collins.mobileconfig")
    check("/collins.mobileconfig carries it", code == 200 and b"com.apple.security.root" in body, code)
    code, headers, _body = phone.get("/static/app.css")
    check("the style sheet", code == 200 and headers.get("Content-Type", "").startswith("text/css"), code)
    code, _headers, body = phone.get("/")
    check("any other page is still to come", code == 200 and b"next version" in body, code)
    code, headers, body = phone.get("/cert", headers={"Host": "elsewhere.example"})
    check("another name is misdirected", (code, body) == (421, b""), (code, body[:80]))
    check("and that answer has the headers too", headers.get("X-Frame-Options") == "DENY", headers.items())
    code, headers, _body = phone.get("/cert", method="HEAD")
    check("HEAD is not served", code == 405 and headers.get("Allow") == "GET, POST", code)
    check("the certificate's directory is ours alone", os.stat(f"{E2E}/web").st_mode & 0o777 == 0o700)
    check("and its key", os.stat(f"{E2E}/web/{webcert.KEY_FILE}").st_mode & 0o777 == 0o600)


def check_plain_http(phone: Phone) -> None:
    with phone.plain() as conn:
        conn.sendall(phone.request_head("GET /cert HTTP/1.1"))
        data, _closed = read_to_end(conn)
    check("plain HTTP is answered with none", b"HTTP/" not in data, data[:60])


def check_garbage(phone: Phone) -> None:
    """What libsoup answers with no handler asked."""
    with phone.connect() as conn:
        conn.sendall(b"what is this\r\n\r\n")
        data, closed = read_to_end(conn)
    check("a request it cannot read ends the connection", closed, data[:80])
    if data:
        policy = b"Content-Security-Policy: default-src 'none'"
        check("with the headers of every response", policy in data, data)


def check_one_response(phone: Phone) -> None:
    with phone.connect() as conn:
        head = phone.request_head("GET /static/app.css HTTP/1.1", "Connection: keep-alive")
        conn.sendall(head)
        first, closed = read_to_end(conn)
        check("one response, and the connection is closed", closed and first.count(b"HTTP/1.1 200") == 1)
        try:
            conn.sendall(head)
            second, _closed = read_to_end(conn)
        except OSError:
            second = b""
    check("a second request finds it closed", second == b"", second[:60])


def check_sources(service: Service, phone: Phone) -> None:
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


def check_cap(phone: Phone) -> None:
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


def check_bodies(service: Service, phone: Phone) -> None:
    before = service.memory_mb()
    size = 64 * 1024 * 1024
    with phone.connect() as conn:
        conn.sendall(phone.request_head("POST /pair HTTP/1.1", f"Content-Length: {size}"))
        sent, block = 0, b"x" * 65536
        try:
            while sent < size:
                conn.sendall(block)
                sent += len(block)
        except OSError:
            pass
        data, closed = read_to_end(conn)
    grown = service.memory_mb() - before
    check("64 MiB of body is cut off", closed and sent < size, f"{sent} bytes sent")
    check("with no answer", data == b"", data[:60])
    check("and the service has not grown by it", grown < 16, f"{grown:.1f} MiB")

    with phone.connect() as conn:
        chunk = b"1000\r\n" + b"x" * 4096 + b"\r\n"
        conn.sendall(phone.request_head("POST /pair HTTP/1.1", "Transfer-Encoding: chunked"))
        conn.sendall(chunk * 16 + b"0\r\n\r\n")
        data, _closed = read_to_end(conn)
    check("a chunked POST is told it needs a length", data.startswith(b"HTTP/1.1 411"), data[:60])
    code, _headers, _body = phone.get("/pair", method="POST", body=b"x" * 100)
    check("a POST of 100 bytes is answered", code == 404, code)
    code, _headers, _body = phone.get("/pair", method="PUT", body=b"x" * 1000)
    check("a refused method with a body is answered", code == 405, code)
    code, _headers, _body = phone.get("/cert", body=b"x" * 1024)
    check("a GET that carries a body is answered", code == 200, code)

    with phone.connect() as conn:
        conn.sendall(phone.request_head("POST /pair HTTP/1.1", f"Content-Length: {5 * 1024 * 1024}"))
        began = time.monotonic()
        data, closed = read_to_end(conn)
        took = time.monotonic() - began
    check("a body that never comes is closed at the idle timeout",
          closed and data == b"" and IDLE_S - 0.5 < took < IDLE_S + 3, (closed, data[:60], took))  # fmt: skip


def check_drip(phone: Phone) -> None:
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
    shutil.copy(CERT, old)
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


def check_off(service: Service, descriptors: int) -> None:
    port = int(service.status()["url"].rstrip("/").rsplit(":", 1)[1])
    service.set(web_enabled=False)
    status = service.status()
    check("switched off, it says so", (status["enabled"], status["listening"]) == (False, False), status)
    refused = Phone(port, host="127.0.0.2").refused()
    check("and nothing answers", "ConnectionRefused" in refused, refused)
    now = service.settled_descriptors(descriptors)
    check("no descriptor is left of any of it", now <= descriptors, f"{descriptors} before, {now} now")


def main() -> int:
    service = Service()
    status = service.status()
    check("off, until somebody switches it on", not status["enabled"] and not status["listening"], status)
    check("with nothing made for it", not os.path.exists(f"{E2E}/web"))
    # Once on and off, so that what a first listener makes for good is made.
    port = serve(service)
    Phone(port).get("/cert")
    service.set(web_enabled=False)
    time.sleep(0.5)
    descriptors = service.descriptors()

    phone = Phone(serve(service))
    check_pages(service, phone)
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
    check_off(service, descriptors)
    print(f"{PASSED} ok, {FAILED} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        e2e_service.clear_scratch(E2E)
    sys.exit(code)
