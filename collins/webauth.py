# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Who may use the web interface: the rules, with no listener in sight.

The mobile web interface (`~/specs/collins/mobile-web.md` §3.4) lets a phone
in by three locks, each of them here and each a pure function or a small
object over an injected clock:

- **the source**: an address on the allow list (`parse_sources`,
  `source_allowed`), of private networks unless the list says `*`, an address
  the machine itself holds (`address_is_own`) only when the list names it by
  host;
- **the name**: a `Host` header that is one of the listener's own
  (`host_allowed`);
- **the device**: a cookie holding a token whose SHA-256 is on file
  (`DeviceBook` over a `DeviceFile`), handed out once against a pairing code (`PairingCodes`)
  that only the API mints. A form also carries `csrf_for` of that token.

Whatever cannot be read is refused: a setting that does not parse, an address
that is none, a header with two cookies of our name. Nothing here answers a
request, logs a token or raises on what a client sent.

Every object is one thread's (the service's main loop). Standard library only,
and pure but for three: `address_is_own` and `machine_addresses` ask the
kernel, `DeviceFile` is a file.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import socket
import time
import unicodedata
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path

log = logging.getLogger(__name__)

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network

# -- addresses -----------------------------------------------------------------

# What a bind address and an allowed source say for "all of them".
EVERY = "*"
EVERY_NETWORK: tuple[Network, ...] = (ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0"))

# The one list a bind address and an allowed source are both held to, `EVERY` aside.
# Written out because `ipaddress.is_private` is another list: false for CGNAT
# (what Tailscale hands out), true for documentation and benchmark ranges.
PRIVATE_NETWORKS: tuple[Network, ...] = tuple(
    ipaddress.ip_network(text)
    for text in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "fc00::/7",
        "::1/128",
    )
)

SOURCES_MAX = 64


def parse_address(value: object) -> Address | None:
    """An address from its text (or one already parsed), else None. One with
    a zone (`fe80::1%eth0`) is None too: the zone takes any text at all, two
    spellings of one address would compare unequal, and only link-local
    addresses need one, which `PRIVATE_NETWORKS` does not hold."""
    if isinstance(value, str):
        try:
            value = ipaddress.ip_address(value.strip())
        except ValueError:
            return None
    if not isinstance(value, Address) or getattr(value, "scope_id", None) is not None:
        return None
    return value


def _is_private(network: Network) -> bool:
    return any(
        network.version == private.version and network.subnet_of(private) for private in PRIVATE_NETWORKS
    )


_UNSPECIFIED = (ipaddress.ip_address("::"), ipaddress.ip_address("0.0.0.0"))


def bind_allowed(text: str) -> Address | None:
    """The address to listen on, or None when *text* is neither one address
    inside `PRIVATE_NETWORKS` nor every address of the machine: `*` (IPv6's
    `::`, on which IPv4 is heard too) or `0.0.0.0` (IPv4 alone). Those two are
    `is_unspecified`, which is how the rest tells."""
    address = parse_address("::" if text.strip() == EVERY else text)
    if address in _UNSPECIFIED:  # and no spelling of one inside the other family
        return address
    if address is None or not _is_private(ipaddress.ip_network(address)):
        return None
    return address


def parse_sources(text: str) -> list[Network] | None:
    """The networks an allow list names, separated by spaces or commas; `[]`
    for an empty one. `*` is every address there is, public ones included.
    None when any other token does not parse or is not inside a private
    network, or there are more than `SOURCES_MAX`: an allow list is never half
    applied."""
    tokens = [token for token in re.split(r"[\s,]+", text) if token]
    if len(tokens) > SOURCES_MAX:
        return None
    networks: list[Network] = []
    for token in tokens:
        if token == EVERY:
            networks.extend(EVERY_NETWORK)
            continue
        if "%" in token:  # a zone, as in parse_address
            return None
        try:
            network = ipaddress.ip_network(token, strict=False)
        except ValueError:
            return None
        if not _is_private(network):
            return None
        networks.append(network)
    return networks


def source_allowed(
    addr: object, networks: Iterable[Network] | None, bind: object, own: Callable[[Address], bool]
) -> bool:
    """Whether a connection from *addr* may talk to the listener on *bind*.

    An address in none of *networks* may not, one that an entry names by host
    may, and one that only a range holds may unless it is the machine itself:
    *bind*, any loopback, or whatever *own* says the machine holds (the
    listener passes `address_is_own`). `*` is a range in this too. A local
    process, a sandboxed session's agent included, arrives from whichever of the
    machine's addresses it likes, so a range written for phones must cover none
    of them.

    An IPv4-mapped IPv6 address is the IPv4 one it carries. Refused for want
    of an answer: *networks* None (a list that did not parse), an *addr* or a
    *bind* that is no address, an *own* that raises. *own* is asked last, so a
    stranger costs nothing."""
    source, listener = parse_address(addr), parse_address(bind)
    if source is None or listener is None or networks is None:
        return False
    source, listener = _unmapped(source), _unmapped(listener)
    entries = [network for network in networks if source in network]
    if not entries:
        return False
    if any(network.prefixlen == network.max_prefixlen for network in entries):
        return True
    if source == listener or source.is_loopback:
        return False
    try:
        return not own(source)
    except Exception:
        return False


def address_is_own(addr: object) -> bool:
    """Whether the machine holds *addr* at this instant, asked of the kernel:
    a UDP socket can be bound to an address of the machine (one of an
    interface that is down, a VPN's and all of 127.0.0.0/8 included) and to no
    other. Nothing is sent, no TCP port is taken and it does not block.

    True is the strict answer (`source_allowed` then wants a host entry), so
    it is the answer to everything but the kernel's own "not available": no
    descriptors left, no such family, an *addr* that is no address. A box with
    `ip_nonlocal_bind` on says True to every address."""
    address = parse_address(addr)
    if address is None:
        return True
    address = _unmapped(address)
    try:
        probe = socket.socket(socket.AF_INET6 if address.version == 6 else socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return True
    try:
        probe.bind((str(address), 0))
    except OSError as err:
        return err.errno != errno.EADDRNOTAVAIL
    finally:
        probe.close()
    return True


def machine_addresses(bind: Address) -> list[Address]:
    """The addresses a listener on *bind*, an unspecified one, is reached at:
    first the one the machine's default route goes out from, last loopback,
    which is always there. No link-local one (a browser can't open it) and no
    temporary or deprecated IPv6 one (gone in a day). Read from /proc, so
    nothing is sent; what cannot be read is left out."""
    loopback = [ipaddress.ip_address("127.0.0.1")]
    found: set[Address] = set()
    with contextlib.suppress(OSError):
        found.update(_ipv4_held(Path("/proc/net/fib_trie").read_text(encoding="ascii")))
    if bind.version == 6:
        with contextlib.suppress(OSError):
            found.update(_ipv6_held(Path("/proc/net/if_inet6").read_text(encoding="ascii")))
    if ipaddress.ip_address("::1") in found:
        loopback.append(ipaddress.ip_address("::1"))
    found = {address for address in found if not address.is_loopback and not address.is_link_local}
    first = _outgoing()
    rest = sorted(found - {first}, key=lambda address: (address.version, address))
    return [*([first] if first in found else []), *rest, *loopback]


def _ipv4_held(fib_trie: str) -> set[Address]:
    """The IPv4 addresses of the machine: `/32 host LOCAL` under each one."""
    held: set[Address] = set()
    address = None
    for line in fib_trie.splitlines():
        text = line.strip()
        if text.startswith("|-- "):
            address = parse_address(text[4:])
        elif text == "/32 host LOCAL" and address is not None:
            held.add(address)
    return held


_IFA_F_TEMPORARY, _IFA_F_DEPRECATED = 0x01, 0x20


def _ipv6_held(if_inet6: str) -> set[Address]:
    """The IPv6 addresses that last: address, index, prefix, scope, flags, name."""
    held: set[Address] = set()
    for line in if_inet6.splitlines():
        with contextlib.suppress(ValueError, IndexError):
            fields = line.split()
            if not int(fields[4], 16) & (_IFA_F_TEMPORARY | _IFA_F_DEPRECATED):
                held.add(ipaddress.IPv6Address(bytes.fromhex(fields[0])))
    return held


def _outgoing() -> Address | None:
    """The address the default route goes out from: connecting a UDP socket
    asks the kernel for it and sends nothing."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # a documentation address
            return parse_address(probe.getsockname()[0])
    except OSError:
        return None


def _unmapped(address: Address) -> Address:
    return getattr(address, "ipv4_mapped", None) or address


# -- the listener's names --------------------------------------------------------

NAMES_MAX = 8
_NAME = re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*")
_NAME_LEN_MAX = 253


def valid_names(names: str | Iterable[str]) -> list[str]:
    """The DNS names out of the `web_names` setting (its text, or a list of
    names): the first `NAMES_MAX` that are names, as typed, each once
    whatever its case. What goes in the certificate and what `Host` may say
    are both this list."""
    out: dict[str, str] = {}
    for name in names.split() if isinstance(names, str) else names:
        if len(name) <= _NAME_LEN_MAX and _NAME.fullmatch(name):
            out.setdefault(name.lower(), name)
    return list(out.values())[:NAMES_MAX]


def host_allowed(header: str | None, bind: object, port: int, names: str | Iterable[str]) -> bool:
    """Whether a request's `Host` is the listener's own: `<bind>:<port>` (an
    IPv6 address in brackets) or `<name>:<port>`, whatever the case. The port
    is always there: a browser leaves out 443 alone, and `web_port` is 1024
    to 65535. For a listener on every address, *bind* is the one the connection
    came in on: a name that a stranger points here is still refused."""
    address = parse_address(bind)
    if not header or not header.isascii() or address is None:
        return False
    address = _unmapped(address)
    own = f"[{address}]" if address.version == 6 else str(address)
    return header.lower() in {f"{host.lower()}:{port}" for host in (own, *valid_names(names))}


# -- devices ---------------------------------------------------------------------

DEVICES_MAX = 20
DEVICE_NAME_MAX = 64
TOUCH_S = 3600  # how often a device's last_seen is written, at most

_COOKIE_MAX_AGE_S = 31_536_000  # a year

_DEVICE_ID = re.compile(r"[0-9a-f]{16}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")  # secrets.token_urlsafe(32)
_SHA256 = re.compile(r"[0-9a-f]{64}")


_NOT_IN_A_NAME = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def clean_name(text: str) -> str:
    """A device's name as it is kept and shown: no control or format
    character, line separator or lone surrogate (it comes from the phone, and
    a bidi override would rewrite the line it is listed on), stripped, at most
    `DEVICE_NAME_MAX` characters, "Phone" when nothing is left."""
    kept = "".join(ch for ch in text if unicodedata.category(ch) not in _NOT_IN_A_NAME)
    return kept.strip()[:DEVICE_NAME_MAX].strip() or "Phone"


def is_time(value: object) -> bool:
    """Whether a value out of a JSON file can be a time: a finite number. JSON
    has integers of any length, and one too long for a float is none."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def clean_devices(raw: object) -> dict[str, dict]:
    """The table of paired devices as its file gave it: the rows that are whole
    (`{"name", "token_sha256", "created", "last_seen", "source"}` under a
    device id), the first `DEVICES_MAX` of them, nothing else in one."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict] = {}
    for device_id, row in raw.items():
        if len(out) == DEVICES_MAX:
            break
        if not (isinstance(device_id, str) and _DEVICE_ID.fullmatch(device_id) and isinstance(row, dict)):
            continue
        name, digest, source = row.get("name"), row.get("token_sha256"), row.get("source")
        created, last_seen = row.get("created"), row.get("last_seen")
        if not (isinstance(name, str) and isinstance(source, str) and isinstance(digest, str)):
            continue
        if not (_SHA256.fullmatch(digest) and is_time(created) and is_time(last_seen)):
            continue
        address = parse_address(source)
        out[device_id] = {
            "name": clean_name(name),
            "token_sha256": digest,
            "created": float(created),
            "last_seen": float(last_seen),
            "source": str(_unmapped(address)) if address is not None else "",
        }
    return out


class DeviceFile:
    """The paired devices on disk: `devices.json` in the app id's web
    directory (`webcert.DEVICES_FILE`), beside the certificate they were
    paired under, 0600.

    Not a key of state.json, which every app id's service writes whole from
    its own memory: a phone paired with one would pass at another, and a
    revoke would be written back by the other's next save. This file has one
    writer, the one service its app id allows."""

    def __init__(self, path: str | os.PathLike) -> None:
        self._path = Path(path)
        self._devices: dict[str, dict] | None = None  # once read
        self._behind = False  # the file, after a write that failed
        self._on_file: frozenset[str] = frozenset()  # whom it lists, as far as we know

    def read(self) -> dict[str, dict]:
        """The devices by id, a copy. Read from the file once; one that is
        missing, unreadable or no table is no devices, and phones pair again."""
        return {device_id: dict(row) for device_id, row in self._table().items()}

    def write(self, device_id: str | None, row: dict | None) -> None:
        """Keep a device's row, or with None forget the device, with no id
        every one of them: in memory first, then the whole file, unless that
        would change nothing.

        OSError when the file could not be written, with the change standing
        in memory: a revoked device is out for the service's life even on a
        full disk, and the next write that works, whatever it is for, takes it
        off the disk (`unsaved` until then).
        ValueError, and nothing changed, for a row that is not whole."""
        devices = dict(self._table())
        if row is not None:
            clean = clean_devices({device_id: row})
            if not clean:
                raise ValueError("not a whole device row")
            devices.update(clean)
        elif device_id is None:
            devices.clear()
        else:
            devices.pop(device_id, None)
        if devices == self._devices and not self._behind:
            return
        self._devices = devices
        self._behind = True
        self.save()

    def pending(self) -> frozenset[str]:
        """The devices that are out and that the file still lists: revokes that
        a service reading it now would not know of."""
        return self._on_file.difference(self._devices or ())

    @property
    def unsaved(self) -> bool:
        """Whether there is such a revoke. Not so for a stamp that could not be
        written, which costs nobody anything."""
        return bool(self.pending())

    def save(self) -> None:
        """Write the table as it is in memory. OSError as in `write`."""
        devices = self._table()
        self._save(devices)
        self._behind, self._on_file = False, frozenset(devices)

    def discard(self) -> None:
        """Remove the file, and with it every device: what is left when a
        revoke cannot be written (removing takes no room on a full disk).
        OSError, and nothing changed, when that cannot be done either."""
        self._path.unlink(missing_ok=True)
        self._devices, self._behind, self._on_file = {}, False, frozenset()

    def _table(self) -> dict[str, dict]:
        if self._devices is None:
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                raw = None
            except (OSError, ValueError, RecursionError) as err:
                log.warning("webauth: no devices read from %s: %s", self._path, err)
                raw = None
            self._devices = clean_devices(raw)
            self._on_file = frozenset(self._devices)
        return self._devices

    def _save(self, devices: dict[str, dict]) -> None:
        tmp = self._path.with_name(self._path.name + ".tmp")
        tmp.unlink(missing_ok=True)
        try:
            descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
            with open(descriptor, "w", encoding="utf-8") as handle:
                json.dump(devices, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._path)
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise


# -- the cookie ------------------------------------------------------------------


def cookie_name(port: int) -> str:
    """The cookie of the listener on *port*. The port is in the name because
    browsers keep cookies per host and not per port: two services on one
    address would overwrite each other's at every pairing. The name confines
    nothing: any HTTPS server on the host is sent it, whatever its port."""
    return f"__Host-collins_web_{port}"


def cookie_header(device_id: str, token: str, port: int) -> str:
    """The `Set-Cookie` value that pairs a browser. The `__Host-` prefix makes
    the browser itself insist on `Secure`, `Path=/` and no `Domain`. `Lax` and
    not `Strict`: Chrome on Android launches an installed app as a navigation
    from nowhere, which a `Strict` cookie is left out of, and the app would ask
    to be paired at every launch. `Lax` goes with such a GET, and no GET changes
    anything; it goes with no other site's POST."""
    return (
        f"{cookie_name(port)}={device_id}.{token}; Secure; HttpOnly; SameSite=Lax; Path=/; "
        f"Max-Age={_COOKIE_MAX_AGE_S}"
    )


def cleared_cookie_header(port: int) -> str:
    """The `Set-Cookie` value that makes the browser drop the cookie."""
    return f"{cookie_name(port)}=; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"


def parse_cookie(header: str | None, port: int) -> tuple[str, str] | None:
    """`(device id, token)` out of a request's `Cookie` header, or None when
    the cookie of *port*'s listener is not there, is there twice, or is not of
    the shape we set. Another port's is not looked at. Says nothing about
    whether the pair is any good: `DeviceBook.check`."""
    ours = cookie_name(port)
    values = [
        value
        for name, _eq, value in (part.strip(" \t").partition("=") for part in (header or "").split(";"))
        if name == ours
    ]
    if len(values) != 1:
        return None
    device_id, _dot, token = values[0].partition(".")
    if not (_DEVICE_ID.fullmatch(device_id) and _TOKEN.fullmatch(token)):
        return None
    return device_id, token


def _token_sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_for(token: str) -> str:
    """The hidden `csrf` field of every form a device is served: made of its
    own token, so the service keeps nothing for it. Not to be dropped because
    the cookie is `SameSite=Lax`: to a browser a page from another port of
    our address is the same site, and only this and `Origin` stop it."""
    return hmac.new(token.encode(), b"collins-web-csrf", hashlib.sha256).hexdigest()[:32]


def csrf_matches(token: str, field: str | None) -> bool:
    """Whether a posted *field* is the token's, in constant time and for any
    text at all (`compare_digest` raises on a string that is not ASCII)."""
    return hmac.compare_digest(csrf_for(token).encode(), (field or "").encode("utf-8", "replace"))


class TooManyDevices(Exception):
    """`DEVICES_MAX` are paired: one has to be revoked first."""


class DeviceBook:
    """The paired devices, over `DeviceFile.read` and `DeviceFile.write`:
    *read* returns the table, *write* puts one row in it or, with None, takes
    it out, and with no id either takes out all. A token is returned once, by
    `pair`, and only its SHA-256 is ever stored."""

    def __init__(
        self,
        read: Callable[[], Mapping[str, dict]],
        write: Callable[[str | None, dict | None], None],
        clock: Callable[[], float] = time.time,
        pending: Callable[[], Collection[str]] = frozenset,
    ) -> None:
        """*pending* is `DeviceFile.pending`."""
        self._read = read
        self._write = write
        self._clock = clock
        self._pending = pending

    def pair(self, name: str, source: str) -> tuple[str, str]:
        """A new device: `(its id, its token)`. *source* is the address it
        paired from, kept for the user to recognise it by. `TooManyDevices`
        with nothing written, or what the write raised with the device gone
        again: no token is handed out for a row that is not on disk."""
        devices = self._read()
        if len(devices) >= DEVICES_MAX:
            raise TooManyDevices(f"{DEVICES_MAX} devices are paired")
        device_id = secrets.token_hex(8)
        while device_id in devices:
            device_id = secrets.token_hex(8)
        token = secrets.token_urlsafe(32)
        now = self._clock()
        row = {
            "name": clean_name(name),
            "token_sha256": _token_sha256(token),
            "created": now,
            "last_seen": now,
            "source": source,
        }
        try:
            self._write(device_id, row)
        except OSError:
            with contextlib.suppress(OSError):
                self._write(device_id, None)
            raise
        return device_id, token

    def check(self, cookie: str | None, port: int) -> str | None:
        """The device a request's `Cookie` header authenticates to the
        listener on *port*, or None."""
        parsed = parse_cookie(cookie, port)
        if parsed is None:
            return None
        device_id, token = parsed
        row = self._read().get(device_id)
        if row is None:
            return None
        good = hmac.compare_digest(_token_sha256(token).encode(), str(row.get("token_sha256")).encode())
        return device_id if good else None

    def touch(self, device_id: str) -> None:
        """The device was just seen. Written at most once in `TOUCH_S`, or a
        page load would be a write of the file; at once when the stamp on
        file is in the future (the clock was set back). A write that fails is
        logged: no request is worth refusing for a stamp."""
        row = self._read().get(device_id)
        if row is None:
            return
        now = self._clock()
        if not 0 <= now - row["last_seen"] < TOUCH_S:
            try:
                self._write(device_id, {**row, "last_seen": now})
            except OSError as err:
                log.warning("webauth: last_seen not written: %s", err)

    def revoke(self, device_id: str) -> bool:
        """Forget a device; False when there is no such one. What the write
        raises is raised, with the device already refused; asked again, it is
        written again, until it is on disk."""
        if device_id not in self._read() and device_id not in self._pending():
            return False
        self._write(device_id, None)
        return True

    def revoke_all(self) -> int:
        """Forget every device: how many there were. Written with none there
        too, which a file that has everything makes nothing of: what an earlier
        write left on disk goes."""
        count = len(self._read())
        self._write(None, None)
        return count


# -- pairing codes ---------------------------------------------------------------

CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford's base32
CODE_LENGTH = 8
CODE_LIFE_S = 600
CODES_MAX = 3  # live at once
FAILURES_MAX = 10  # in any FAILURE_WINDOW_S, from every source together
FAILURE_WINDOW_S = 600
LOCK_S = 600

# What people type for what they read: lower case is folded first.
_FOLD = str.maketrans({"I": "1", "L": "1", "O": "0", "-": None})


def _elapsed() -> float:
    """Seconds that no clock change moves and a suspend does count in, so
    that ten minutes are ten minutes."""
    return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


def fold_code(text: str) -> str:
    """A code as typed, brought to the alphabet's spelling: no dashes or
    spaces, upper case, I and L as 1, O as 0."""
    return "".join(text.split()).upper().translate(_FOLD)


def shown_code(text: str) -> str:
    """*text* as a code is shown, `XXXX-XXXX`, or "" when it cannot be one.
    Says nothing about whether it is live."""
    code = fold_code(text)
    if len(code) != CODE_LENGTH or not set(code) <= set(CODE_ALPHABET):
        return ""
    return f"{code[:4]}-{code[4:]}"


class PairingCodes:
    """The live pairing codes, in memory only.

    A code is good for `CODE_LIFE_S`, once; a fourth drops the oldest.
    `FAILURES_MAX` wrong codes within `FAILURE_WINDOW_S` void every live one
    and refuse all pairing for `LOCK_S`, *on_locked* being called once with
    the source of the last. An attempt made while it is locked, a right one
    included, is refused unread and counts for nothing, so a lock always ends
    when it said it would (`locked_for`). A code can be minted meanwhile; it
    cannot be used before the lock is over, and its own time runs."""

    def __init__(
        self,
        on_locked: Callable[[str], None] | None = None,
        clock: Callable[[], float] = _elapsed,
    ) -> None:
        self._on_locked = on_locked
        self._clock = clock
        self._codes: OrderedDict[str, float] = OrderedDict()  # code -> when it dies, oldest first
        self._failures: deque[float] = deque()
        self._locked_until: float | None = None

    def mint(self) -> str:
        """A new code, as it is shown: `XXXX-XXXX`."""
        self._expire()
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        self._codes.pop(code, None)
        self._codes[code] = self._clock() + CODE_LIFE_S
        while len(self._codes) > CODES_MAX:
            self._codes.popitem(last=False)
        return shown_code(code)

    def locked_for(self) -> int:
        """The seconds, rounded up, for which pairing is still paused after
        too many wrong codes; 0 when it is not."""
        if self._locked_until is None:
            return 0
        left = math.ceil(self._locked_until - self._clock())
        if left <= 0:
            self._locked_until = None
            return 0
        return left

    def locked(self) -> bool:
        """Whether pairing is paused (`locked_for`)."""
        return self.locked_for() > 0

    def redeem(self, text: str, source: str) -> bool:
        """Use the code typed as *text*, from *source*. True exactly once per
        code; False for a wrong, expired or used one, and for any while
        `locked`."""
        if self.locked():
            return False
        self._expire()
        typed = fold_code(text).encode("utf-8", "replace")
        match = None
        for code in self._codes:  # every one, whatever the first said
            if hmac.compare_digest(code.encode(), typed):
                match = code
        if match is not None:
            del self._codes[match]
            return True
        self._fail(source)
        return False

    def _expire(self) -> None:
        now = self._clock()
        for code in [code for code, dies in self._codes.items() if now >= dies]:
            del self._codes[code]

    def _fail(self, source: str) -> None:
        now = self._clock()
        self._failures.append(now)
        while now - self._failures[0] >= FAILURE_WINDOW_S:
            self._failures.popleft()
        if len(self._failures) < FAILURES_MAX:
            return
        self._failures.clear()
        self._codes.clear()
        self._locked_until = now + LOCK_S
        if self._on_locked is not None:
            self._on_locked(source)


# -- the request rate ------------------------------------------------------------

REQUESTS_PER_S = 20
BUCKETS_MAX = 256


class TokenBucket:
    """*rate* requests a second, and *burst* at once after a quiet while (as many
    as *rate*, unless told)."""

    def __init__(
        self,
        rate: float = REQUESTS_PER_S,
        clock: Callable[[], float] = time.monotonic,
        burst: float | None = None,
    ) -> None:
        self._rate = rate
        self._clock = clock
        self._burst = float(rate if burst is None else burst)
        self._left = self._burst
        self._at = clock()

    def take(self) -> bool:
        """Whether one more request may be answered now."""
        now = self._clock()
        self._left = min(self._burst, self._left + max(0.0, now - self._at) * self._rate)
        self._at = now
        if self._left < 1:
            return False
        self._left -= 1
        return True


class SourceBuckets:
    """A `TokenBucket` per source address, for the `BUCKETS_MAX` seen last."""

    def __init__(self, rate: float = REQUESTS_PER_S, clock: Callable[[], float] = time.monotonic) -> None:
        self._rate = rate
        self._clock = clock
        self._buckets: OrderedDict[object, TokenBucket] = OrderedDict()

    def __len__(self) -> int:
        return len(self._buckets)

    def take(self, addr: object) -> bool:
        """Whether one more request from *addr* may be answered now."""
        address = parse_address(addr)
        key = _unmapped(address) if address is not None else None
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = self._buckets[key] = TokenBucket(self._rate, self._clock)
            while len(self._buckets) > BUCKETS_MAX:
                self._buckets.popitem(last=False)
        self._buckets.move_to_end(key)
        return bucket.take()
