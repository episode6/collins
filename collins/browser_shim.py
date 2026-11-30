"""The browser opener Collins puts in front of every session and panel shell.

A shell the service spawns unsandboxed gets, when `redirect_browser_opens`
is on, a directory of two small scripts at the front of its `PATH` and
`BROWSER` pointing at one of them (`mcptools.write_browser_bin`,
`mcptools.browser_environment`): `xdg-open`, which shadows the desktop's,
and `collins-open-url`, which `BROWSER` names (Python's `webbrowser`, `gh`,
`git web--browse`, npm and most CLIs read it). Both exec this module. An
http(s) URL goes to the session's `open_in_browser` tool over the MCP
socket, so it opens in the browser of the person at the Collins window,
which over a remote connection is not the service's machine. Everything
else goes to the opener the shell would have used without Collins.

Who is calling is the service's business, not this module's: it reads the
peer's pid off the socket (`SO_PEERCRED`) and walks `/proc` up to a
session's agent or to one of its panel shells (`SessionTools.find`,
`find_shell_owner`). A program run anywhere else gets the tool's identity
refusal and lands on the fallback.

Rules:

- **Stdlib only**, and nothing from `collins` but `mcp_shim` (stdlib only
  itself), for the shim's reason: a half-upgraded install must not break a
  `gh pr view --web`.
- **Never lose a URL.** Any refusal (the tool switched off, no window open,
  a sandboxed session's box not offering it, the URL rule, Collins gone)
  falls back to the real `xdg-open` with the environment Collins changed
  put back; with no opener at all the URL is printed on stderr.
- **Loopback stays here.** A URL whose host is this machine (a dev server
  on `localhost` or `0.0.0.0`), or one that carries such an address as a
  query value (an OAuth page's `redirect_uri=http://localhost:PORT/…`,
  whose listener runs on this machine), goes to the real opener: on a
  remote client's device it would reach nothing, or send the login's
  callback to the wrong machine. A login flow that names its callback any
  other way still opens at the client.
- **No loops.** The fallback's environment carries `REDIRECTED_ENV`, and an
  opener started with it set goes straight to the fallback; the fallback's
  `PATH` drops every directory holding a Collins opener (another
  instance's too, for a service started from a redirected shell), so the
  `xdg-open` it finds is never one of these scripts.
"""

from __future__ import annotations

import ipaddress
import os
import shutil
import sys
from urllib.parse import parse_qsl, urlsplit

from collins import mcp_shim

# The scripts' names in the bin directory (mcptools.write_browser_bin).
XDG_OPEN = "xdg-open"
OPEN_URL = "collins-open-url"

# Set on the shells' environment by the service (mcptools.browser_environment).
BIN_ENV = "COLLINS_BROWSER_BIN"  # the bin directory, dropped from PATH on fallback
FALLBACK_ENV = "COLLINS_BROWSER_FALLBACK"  # the BROWSER the shell had before, if any
REDIRECTED_ENV = "COLLINS_BROWSER_REDIRECTED"  # set on the fallback's environment

_CALL_TIMEOUT = 15.0
# xdg-open's own exit code for "a required tool could not be found".
_EXIT_NO_TOOL = 3


def is_loopback(host: str | None) -> bool:
    """Whether *host* names this machine: mcptools.browser_url_is_loopback's
    rule, mirrored (`localhost`, `ip6-localhost`, `*.localhost`, a loopback
    or unspecified address, an IPv4-mapped one seen through)."""
    if not host:
        return False
    host = host.lower().rstrip(".")
    if host in ("localhost", "ip6-localhost") or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address.is_loopback or address.is_unspecified


def _web_host(value: str) -> str | None:
    """The host of *value* when it is an http(s) URL, else None."""
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() not in ("http", "https"):
            return None
        return parts.hostname
    except ValueError:
        return None


def redirectable(url: str) -> bool:
    """Whether *url* goes to the session's open_in_browser: an http(s) URL
    whose host is not this machine and that hands no address of this
    machine back as a query value (an OAuth page's `redirect_uri`, a
    `callback`: the login's listener runs here, so the page must too).
    The service holds it to the tool's full rule after this (a refusal
    falls back)."""
    host = _web_host(url)
    if not host or is_loopback(host):
        return False
    try:
        query = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    except ValueError:
        return False
    return not any(is_loopback(_web_host(value)) for _name, value in query)


def is_opener_dir(entry: str) -> bool:
    """Whether the `PATH` entry *entry* is a Collins opener directory (any
    instance's): it holds a `collins-open-url`."""
    return os.path.isfile(os.path.join(entry, OPEN_URL))


def fallback_environment(env: dict[str, str]) -> dict[str, str]:
    """*env* with what Collins changed put back: its bin directory off
    `PATH`, `BROWSER` as the shell had it (or unset), the bookkeeping
    variables dropped, and `REDIRECTED_ENV` set so a loop ends here."""
    out = dict(env)
    bin_dir = out.pop(BIN_ENV, None)
    out["PATH"] = os.pathsep.join(
        entry
        for entry in out.get("PATH", "").split(os.pathsep)
        if entry and entry != bin_dir and not is_opener_dir(entry)
    )
    original = out.pop(FALLBACK_ENV, None)
    if original and os.path.basename(original) != OPEN_URL:
        out["BROWSER"] = original
    else:
        out.pop("BROWSER", None)
    out[REDIRECTED_ENV] = "1"
    return out


def _fallback(args: list[str]) -> int:
    """Run the real xdg-open with *args*, or print what can't be opened."""
    env = fallback_environment(dict(os.environ))
    opener = shutil.which(XDG_OPEN, path=env.get("PATH"))
    if opener is not None:
        try:
            os.execve(opener, [opener, *args], env)
        except OSError:
            pass
    for arg in args:
        print(f"Open this in a browser: {arg}", file=sys.stderr)
    return _EXIT_NO_TOOL


def _ask_collins(socket_path: str, url: str) -> bool:
    """Whether the session's open_in_browser took *url*."""
    link = mcp_shim._AppLink(socket_path)
    try:
        reply = link.request(
            {"op": "call", "tool": "open_in_browser", "args": {"url": url}}, _CALL_TIMEOUT
        )
    except (mcp_shim._AppUnavailable, mcp_shim._AppTimeout):
        return False
    finally:
        link._drop()
    return bool(reply.get("ok"))


def run(socket_path: str, args: list[str]) -> int:
    """Open *args*: one URL through Collins when it can take it, anything
    else (more than one argument, a file, a loopback URL, a refusal)
    through the fallback."""
    if os.environ.get(REDIRECTED_ENV) or len(args) != 1 or not redirectable(args[0]):
        return _fallback(args)
    if _ask_collins(socket_path, args[0]):
        return 0
    return _fallback(args)


def main(argv: list[str] | None = None) -> int:
    """`argv` is the script's: the socket path, then the opener's own
    arguments (`mcptools.browser_script`)."""
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        return _EXIT_NO_TOOL
    return run(argv[0], argv[1:])


if __name__ == "__main__":
    sys.exit(main())
