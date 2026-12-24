# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""Which networks this device lends a session (client reach, the design
`~/specs/collins/client-reach.md` §3.4.1): the person's own list (the device
setting `reach_routes`), or, while that is empty, the networks this device is
physically on.

The detection errs toward nothing. A VPN's network, a container bridge and
anything behind a router are never lent unless the person typed them: a route
back to the service's own network would send a session's connections to its
neighbours out through this device.

GTK-free: tests/test_reach_routes.py.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import subprocess
from collections.abc import Callable, Iterable, Sequence

from .api import protocol

log = logging.getLogger(__name__)

# How long each of the two `ip` runs may take: no stream's bytes move
# meanwhile (`ReachClient._current_routes`).
DETECT_S = 1.0
# What no offer may overlap: this network, the loopback, multicast and above.
_FORBIDDEN = tuple(ipaddress.IPv4Network(net) for net in ("0.0.0.0/8", "127.0.0.0/8", "224.0.0.0/3"))
# Where a network has to lie to be found by `detect_routes`: the private
# ranges, and the shared one (carriers', and some home routers').
_PRIVATE = tuple(
    ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
)
_ROUTE_RE = re.compile(r"(?:(?:0|[1-9][0-9]{0,2})\.){3}(?:0|[1-9][0-9]{0,2})/(?:0|[1-9][0-9]?)")


def parse_routes(values: object) -> list[ipaddress.IPv4Network]:
    """The networks of *values* an offer may name: each written `a.b.c.d/n`
    with no host bits set and clear of `_FORBIDDEN`, each once, in the order
    given, at most `protocol.REACH_ROUTES_MAX`. Everything else is dropped.
    The rule the service applies to an offer (`service.reach.clean_routes`,
    held equal by a test), so what this device goes by is what was heard."""
    found: list[ipaddress.IPv4Network] = []
    for text in values if isinstance(values, (list, tuple)) else ():
        if (network := _network(text)) is None or network in found:
            continue
        found.append(network)
        if len(found) >= protocol.REACH_ROUTES_MAX:
            break
    return found


def _network(text: object) -> ipaddress.IPv4Network | None:
    if not isinstance(text, str) or not _ROUTE_RE.fullmatch(text):
        return None
    try:
        network = ipaddress.IPv4Network(text)
    except ValueError:
        return None
    return None if any(network.overlaps(net) for net in _FORBIDDEN) else network


def split_routes(text: str) -> list[str] | None:
    """The list a box of Preferences holds, separated by commas (blanks around
    and between them mean nothing); None when an entry is no network an offer
    may name, or there are more than one may hold."""
    entries = [entry.strip() for entry in text.split(",") if entry.strip()]
    if any(_network(entry) is None for entry in entries):
        return None
    entries = list(dict.fromkeys(entries))
    return entries if len(entries) <= protocol.REACH_ROUTES_MAX else None


def join_routes(routes: object) -> str:
    """*routes* as `split_routes` reads them back, what is no text left out."""
    return ", ".join(r for r in routes if isinstance(r, str)) if isinstance(routes, (list, tuple)) else ""


def effective_routes(setting: object, detected: Iterable[str]) -> list[str]:
    """What an offer names: the person's list when it has anything in it, else
    *detected*. A list none of which can be used offers nothing: whoever wrote
    one did not ask for the detection."""
    chosen = setting if _is_list(setting) else list(detected)
    return [str(network) for network in parse_routes(chosen)]


def current_routes(setting: object) -> list[str] | None:
    """`effective_routes`, the detection run only when it is needed; None when
    that could not tell (`detect_routes`). It runs programs: never on the main
    loop."""
    detected = [] if _is_list(setting) else detect_routes()
    return None if detected is None else effective_routes(setting, detected)


def _is_list(setting: object) -> bool:
    return isinstance(setting, (list, tuple)) and bool(setting)


def detect_routes(run: Callable = subprocess.run) -> list[str] | None:
    """The private networks this device is physically on: a route of the main
    table with no gateway, over an Ethernet or Wi-Fi device that is up. None
    when they could not be read, which is not the same as being on none. Runs
    `ip` twice, `DETECT_S` each at most."""
    try:
        links = _ip(run, "-json", "-details", "link", "show")
        routes = _ip(run, "-4", "-json", "route", "show", "table", "main")
        physical = {link["ifname"] for link in links if _is_physical(link)}
        found = {_network(route.get("dst")): None for route in routes if _is_direct(route, physical)}
    except Exception as exc:  # no `ip`, too slow, not JSON, another shape: all one here
        log.info("reach routes: this device's networks were not read: %s", type(exc).__name__)
        return None
    return [
        str(network)
        for network in found
        if network is not None
        and any(network.subnet_of(private) for private in _PRIVATE)
        and not any(other not in (None, network) and network.subnet_of(other) for other in found)
    ]


def _ip(run: Callable, *args: str) -> list[dict]:
    done = run(["ip", *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=DETECT_S, check=True)
    entries = json.loads(done.stdout)
    # One entry that is no object is an answer not understood: a read that
    # failed, never a shorter list, which would take a network away at once.
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError("not a list of objects")
    return entries


def _is_physical(link: dict) -> bool:
    """An Ethernet or Wi-Fi device (both read `ether`) with a carrier. Every
    device made in software says what made it in `info_kind`: `wireguard`,
    `tun`, `bridge`, `veth`, `vxlan`, ..."""
    flags: Sequence[str] = link.get("flags") or ()
    return (
        link.get("link_type") == "ether"
        and "UP" in flags
        and "NO-CARRIER" not in flags
        and not (link.get("linkinfo") or {}).get("info_kind")
    )


def _is_direct(route: dict, devices: set[str]) -> bool:
    """A route over one of *devices* with no router on the way (`via` is an
    IPv4 route's IPv6 gateway)."""
    return route.get("dev") in devices and not route.get("gateway") and not route.get("via")
