# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""A phone's browser, as far as the web interface can tell, for the checks and
the route tests: a client that trusts one certificate, keeps its cookies and
sends the headers a browser sends (`browser_headers`).

The headers matter: the listener takes a POST only from a page of its own,
which it reads off `Origin` and `Sec-Fetch-Site`. Python's `http.client` sends
neither, so a check that used it bare would show nothing of what a browser
meets (and once did not: mobile-web spec D42, D43). What a browser sends was
measured with Chrome 159 and Firefox 161. `browser=False` is for the one case
"a client that is no browser".

Standard library only: the unit suite imports it.
"""

from __future__ import annotations

import http.client
import socket
import ssl
from urllib.parse import urlencode

FORM = "application/x-www-form-urlencoded"


def browser_headers(method: str, host: str, *, page: str = "", fetch: bool = False) -> dict[str, str]:
    """What a browser adds to a request to `https://<host>` (*host* with its
    port), as a dict. *page* is the path of the page of ours it comes from: a
    form's own, a link's; "" for an address that was typed or scanned, which a
    POST never is. *fetch* is a script's request, and not a page load."""
    ours = f"https://{host}"
    if method == "POST" and not page:
        page = "/"
    headers = {
        "Sec-Fetch-Site": "same-origin" if page else "none",
        "Sec-Fetch-Mode": "cors" if fetch else "navigate",
        "Sec-Fetch-Dest": "empty" if fetch else "document",
    }
    if page:
        headers["Referer"] = f"{ours}{page}"
    if method == "POST":
        headers["Origin"] = ours
    return headers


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


class Phone:
    """A browser that trusts the certificate in the file *anchor* and nothing
    else, connecting from *source* when that is given."""

    def __init__(self, port: int, anchor: str, host: str = "127.0.0.1", source: str | None = None) -> None:
        self.host, self.port, self.source = host, port, source
        self.authority = f"{host}:{port}"
        self.context = ssl.create_default_context(cafile=anchor)
        self.cookies: dict[str, str] = {}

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

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        *,
        headers: dict[str, str] | None = None,
        page: str = "",
        fetch: bool = False,
        browser: bool = True,
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        """One request, on a connection of its own; no redirect is followed.
        *headers* go over the browser's own."""
        sent = browser_headers(method, self.authority, page=page, fetch=fetch) if browser else {}
        if self.cookies:
            sent["Cookie"] = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
        sent.update(headers or {})
        connection = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=10)
        connection.sock = self.connect()
        try:
            connection.request(method, path, body=body, headers=sent)
            answer = connection.getresponse()
            for cookie in answer.headers.get_all("Set-Cookie", []):
                self._keep(cookie)
            return answer.status, answer.headers, answer.read()
        finally:
            connection.close()

    def get(self, path: str, **kw) -> tuple[int, http.client.HTTPMessage, bytes]:
        return self.request("GET", path, **kw)

    def post(
        self, path: str, fields: dict[str, str], *, headers: dict[str, str] | None = None, **kw
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        """A form sent, from the page *page* (its own path, unless told)."""
        kw.setdefault("page", path)
        return self.request(
            "POST", path, urlencode(fields).encode(), headers={"Content-Type": FORM, **(headers or {})}, **kw
        )

    def _keep(self, cookie: str) -> None:
        pair, *attributes = [part.strip() for part in cookie.split(";")]
        name, _eq, value = pair.partition("=")
        if "Max-Age=0" in attributes:
            self.cookies.pop(name, None)
        else:
            self.cookies[name] = value

    def refused(self) -> str:
        """How the handshake ended: "" for one that did not fail."""
        try:
            self.connect().close()
        except ssl.SSLCertVerificationError as err:
            return f"certificate: {err.verify_message}"
        except (ssl.SSLError, OSError) as err:
            return f"closed: {err!r}"
        return ""

    def head(self, method: str, path: str, *lines: str) -> bytes:
        """The head of a request, for one written by hand."""
        sent = {"Host": self.authority, **browser_headers(method, self.authority)}
        lines = (f"{method} {path} HTTP/1.1", *lines, *(f"{name}: {value}" for name, value in sent.items()))
        return "\r\n".join([*lines, "", ""]).encode()
