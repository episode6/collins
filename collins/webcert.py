# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The web interface's certificate, and the one-use authority a phone trusts.

Android installs only an authority's certificate as one to trust (a `CA:FALSE`
one it takes for a client's, and asks for the private key), and Chrome on it
does not hold an installed authority to its name constraints (both measured,
2026-12-27). So `ensure` makes an authority, has it sign one certificate, the
one the service serves, and **keeps no key of the authority's**: it goes from
one openssl to the next through pipes and this process' memory, never to a file
or a log. What is on disk can sign nothing, so a stolen `cert.key` can
impersonate the one address and nothing else. The authority is also fenced, by
name constraints, to exactly what the certificate is for, for whoever does
enforce them (`~/specs/collins/mobile-web.md` §3.3, the user's ruling).

The price is that another address, another list of names, an expiry or a
renewal is another authority, which every phone has to trust again: `ensure`
therefore makes one only for those, for files that are not whole, and for the
self-signed certificate of the versions before, and never because one is merely
close to its end.

A listener on every address (`*`) has one certificate for all the machine held
when it was made. An address the machine gets later is not in it and is no
reason for another here, or each network a laptop joins would have every phone
trust a new one: `WebFront` renews it by itself only while no phone is paired,
and otherwise says that the user should.

`ensure` runs `openssl` and blocks, so it is a worker thread's. The four files
of the web directory (`cert.key`, `cert.pem`, `ca.pem`, `cert.json`) are written
under temporary names and put in place together only once the new certificate
has been verified against its authority, so an openssl that fails leaves the old
ones whole. The certificate's key never leaves the directory (0700, the key 0600).

GTK-free, and no `gi` at all.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import plistlib
import re
import secrets
import socket
import ssl
import subprocess
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from . import clisetup, webauth
from .uistate import write_json_atomic

log = logging.getLogger(__name__)

KEY_FILE = "cert.key"
CERT_FILE = "cert.pem"  # what the service serves
ANCHOR_FILE = "ca.pem"  # the authority that signed it: what a phone trusts
INFO_FILE = "cert.json"
DEVICES_FILE = "devices.json"  # the phones paired under it: webauth.DeviceFile
_KEY_TMP = KEY_FILE + ".tmp"
_CERT_TMP = CERT_FILE + ".tmp"
_ANCHOR_TMP = ANCHOR_FILE + ".tmp"

# iOS refuses more under an anchor the user trusted, and fewer days are more
# re-trusts.
DAYS = 825

# The certificate's O is "Collins (<hostname>)", and X.509 allows 64 characters
# in one: a longer hostname makes openssl fail.
HOSTNAME_MAX = 64 - len("Collins ()")

_OPENSSL_TIMEOUT_S = 30
_STDERR_TAIL = 500

PROBLEM_OPENSSL = "openssl"  # there is no openssl to run
PROBLEM_CERT = "cert"  # it ran and there is no certificate for it

# A name nobody has (RFC 2606). An authority with no DNS name among those it is
# fenced to could sign for every DNS name there is.
_NO_NAME = "collins.invalid"

# The whole of a basicConstraints extension as DER: the extension's id
# (2.5.29.19), critical, and a SEQUENCE that is empty for CA:FALSE, or holds
# TRUE and a path length of 0.
_BASIC_CONSTRAINTS = bytes.fromhex("0603551d13")
_NOT_A_CA = _BASIC_CONSTRAINTS + bytes.fromhex("0101ff04023000")
_A_CA = _BASIC_CONSTRAINTS + bytes.fromhex("0101ff040830060101ff020100")


# -- where it lives ----------------------------------------------------------------


def web_dir(app_id: str) -> Path:
    """The web directory of *app_id*'s service: under the user's data directory,
    whatever the id. Never beside the MCP config of a throwaway one
    (`mcptools.config_dir`), which with no runtime directory is in the temp
    directory, and every sandbox box is given that. Nothing is made here until
    the web interface is on. `COLLINS_WEB_DIR` overrides it. A relative
    `XDG_DATA_HOME` is no answer, as the XDG spec has it: a key must not move
    with the directory the service was started in."""
    if override := os.environ.get("COLLINS_WEB_DIR"):
        return Path(override)
    base = os.environ.get("XDG_DATA_HOME") or ""
    if not os.path.isabs(base):
        base = Path.home() / ".local" / "share"
    return Path(base) / "collins" / app_id / "web"


# -- the certificate asked for -------------------------------------------------------


def _addresses(bind: object) -> list[str]:
    """The addresses of *bind*, one or a list of them (`machine_addresses`)."""
    return [_address(one) for one in (bind if isinstance(bind, list) else [bind])]


def _address(bind: object) -> str:
    """*bind* as it goes in an openssl argument; ValueError for anything but
    one address, so that nothing else ever gets there."""
    address = webauth.parse_address(bind)
    if address is None:
        raise ValueError(f"not an address: {bind!r}")
    return str(address)


def clean_hostname(hostname: str) -> str:
    """The machine's name as it is shown on a phone; "Collins" when nothing
    of it can be."""
    return re.sub(r"[^A-Za-z0-9.-]", "", hostname)[:HOSTNAME_MAX] or "Collins"


def wanted_sans(bind: object, names: str | Iterable[str]) -> list[str]:
    """What the certificate is for, in openssl's words: each address, then each
    name of the `web_names` setting that is one (`webauth.valid_names`)."""
    ips = [f"IP:{address}" for address in _addresses(bind)]
    return [*ips, *(f"DNS:{name}" for name in webauth.valid_names(names))]


def _constraints(bind: object, names: str | Iterable[str]) -> str:
    """The name constraints of the authority: what the certificate is for."""
    hosts = [ipaddress.ip_network(address) for address in _addresses(bind)]
    dns = webauth.valid_names(names) or [_NO_NAME]
    fence = [f"IP:{host.network_address}/{host.netmask}" for host in hosts]
    fence += [f"DNS:{name}" for name in dns]
    return ",".join(["critical", *(f"permitted;{one}" for one in fence)])


def _new_argv(subject: str, hostname: str, days: int, serial_hex: str) -> list[str]:
    return [
        "req", "-x509", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
        "-sha256", "-days", str(int(days)), "-set_serial", f"0x{serial_hex}",
        "-subj", f"/CN={subject}/O=Collins ({clean_hostname(hostname)})",
    ]  # fmt: skip


def anchor_argv(
    bind: object, names: str | Iterable[str], hostname: str, days: int, serial_hex: str
) -> list[str]:
    """The openssl arguments that make the authority, run in the web directory.
    Its key goes to stdout and to no file."""
    return [
        *_new_argv(f"Collins CA for {_addresses(bind)[0]}", hostname, days, serial_hex),
        "-keyout", "/dev/stdout", "-out", _ANCHOR_TMP,
        "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext", "keyUsage=critical,keyCertSign",
        "-addext", "extendedKeyUsage=serverAuth",
        "-addext", f"nameConstraints={_constraints(bind, names)}",
    ]  # fmt: skip


def cert_argv(
    bind: object, names: str | Iterable[str], hostname: str, days: int, serial_hex: str
) -> list[str]:
    """The openssl arguments that make the certificate and its key, signed by
    the authority, whose key is read from stdin. The CN has spaces on purpose:
    openssl holds one that could be a hostname to the name constraints."""
    return [
        *_new_argv(f"Collins at {_addresses(bind)[0]}", hostname, days, serial_hex),
        "-CA", _ANCHOR_TMP, "-CAkey", "/dev/stdin",
        "-keyout", _KEY_TMP, "-out", _CERT_TMP,
        "-addext", "basicConstraints=critical,CA:FALSE",
        "-addext", "keyUsage=critical,digitalSignature",
        "-addext", "extendedKeyUsage=serverAuth",
        "-addext", f"subjectAltName={','.join(wanted_sans(bind, names))}",
    ]  # fmt: skip


VERIFY_ARGV = ["verify", "-x509_strict", "-purpose", "sslserver", "-CAfile", _ANCHOR_TMP, _CERT_TMP]


def needs_remake(cert_json: dict | None, sans: list[str], now: float, every: int = 0) -> bool:
    """Whether the certificate *cert_json* describes has to be replaced: there
    is none, it is for other names, or it has expired. Never for one that is
    merely about to (the user renews that, when their phones are at hand).
    With *every*, the IP version of a listener on every address, other
    addresses are no reason (the module docstring), but going from IPv4 alone to
    both is: that is the user's own doing."""
    if cert_json is None or now >= cert_json.get("not_after", 0):
        return True
    has = cert_json.get("sans", [])
    if not every:
        return sorted(has) != sorted(sans)
    return cert_json.get("every", 0) < every or _names_in(has) != _names_in(sans)


def _names_in(sans: list[str]) -> set[str]:
    return {san for san in sans if san.startswith("DNS:")}


# -- running openssl -----------------------------------------------------------------


def find_openssl() -> str | None:
    """The openssl to run: `COLLINS_OPENSSL`, else the one on the session
    environment's PATH, else the system's. None when there is none."""
    override = os.environ.get("COLLINS_OPENSSL")
    if override:
        return override if os.access(override, os.X_OK) else None
    found = clisetup.which("openssl")
    if found:
        return found
    return "/usr/bin/openssl" if os.access("/usr/bin/openssl", os.X_OK) else None


def run_openssl(
    argv: list[str], cwd: str | os.PathLike, given: bytes = b""
) -> tuple[bool, str, bytes]:
    """Run openssl with *argv* in *cwd* and *given* on its stdin: whether it
    worked, the end of what it said on stderr, and its stdout, which can be a
    key and is never logged. Blocking."""
    openssl = find_openssl()
    if openssl is None:
        return False, "openssl is not installed", b""
    try:
        done = subprocess.run(
            [openssl, *argv],
            cwd=cwd,
            input=given,
            capture_output=True,
            timeout=_OPENSSL_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as err:
        log.warning("webcert: openssl %s did not run: %s", argv[0], err)
        return False, str(err)[-_STDERR_TAIL:], b""
    tail = done.stderr.decode("utf-8", "replace").strip()[-_STDERR_TAIL:]
    if done.returncode != 0:
        log.warning("webcert: openssl %s failed (%s): %s", argv[0], done.returncode, tail)
    return done.returncode == 0, tail, done.stdout


# -- reading one ---------------------------------------------------------------------


def der_from_pem(pem: str) -> bytes:
    """The certificate itself, out of its PEM text; ValueError when it is none."""
    return ssl.PEM_cert_to_DER_cert(pem)


def fingerprint(der: bytes) -> str:
    """The SHA-256 fingerprint as a phone's install screen shows it."""
    return ":".join(f"{byte:02X}" for byte in hashlib.sha256(der).digest())


def is_leaf(der: bytes) -> bool:
    """Whether the certificate says, once, that it is no authority. Looked for
    in the bytes: an openssl whose own config adds `CA:TRUE` and does not let
    `-addext` replace it would make a certificate with both."""
    return der.count(_BASIC_CONSTRAINTS) == 1 and _NOT_A_CA in der


def is_anchor(der: bytes) -> bool:
    """Whether the certificate says, once, that it is an authority with none
    under it."""
    return der.count(_BASIC_CONSTRAINTS) == 1 and _A_CA in der


def _read_der(path: Path) -> bytes:
    return der_from_pem(path.read_text(encoding="ascii"))


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def read_info(webdir: str | os.PathLike) -> dict | None:
    """`cert.json`, what the certificate on disk was made for: `sans`,
    `not_after`, `sha256` (the authority's, which is what a phone trusts),
    `leaf` (the certificate's own), `made` (when; 0 in a file without it), and
    `replaced`, the `sha256` of the one before it ("" with none), and `every`,
    the IP version of the listener on every address it is for, else 0. None when there
    is none, or it is not whole, or `cert.pem` and `ca.pem` beside it are not
    what it describes: that of a version whose certificate signed itself has no
    `leaf`."""
    directory = Path(webdir)
    try:
        info = json.loads((directory / INFO_FILE).read_text(encoding="utf-8"))
        leaf, anchor = _read_der(directory / CERT_FILE), _read_der(directory / ANCHOR_FILE)
        has_key = (directory / KEY_FILE).is_file()
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or not has_key:
        return None
    sans, not_after, made = info.get("sans"), info.get("not_after"), info.get("made")
    if not (isinstance(sans, list) and all(isinstance(san, str) for san in sans)):
        return None
    if not webauth.is_time(not_after):
        return None
    if info.get("sha256") != hashlib.sha256(anchor).hexdigest():
        return None
    if info.get("leaf") != hashlib.sha256(leaf).hexdigest():
        return None
    return {
        "sans": sans,
        "not_after": not_after,
        "sha256": info["sha256"],
        "leaf": info["leaf"],
        "made": made if webauth.is_time(made) else 0,
        "replaced": info["replaced"] if _is_sha256(info.get("replaced")) else "",
        "every": info["every"] if info.get("every") in (4, 6) else 0,
    }


def _last_sha256(directory: Path) -> str:
    """The fingerprint phones may still trust: of the authority on disk,
    whatever state the rest is in, or of the self-signed certificate of an
    earlier version, whose `cert.json` names no `leaf`. "" for neither: a leaf is
    nothing a phone ever trusted."""
    try:
        return hashlib.sha256(_read_der(directory / ANCHOR_FILE)).hexdigest()
    except (OSError, ValueError):
        pass
    try:
        info = json.loads((directory / INFO_FILE).read_text(encoding="utf-8"))
        if isinstance(info, dict) and "leaf" not in info:
            return hashlib.sha256(_read_der(directory / CERT_FILE)).hexdigest()
    except (OSError, ValueError):
        pass
    return ""


# -- having one ----------------------------------------------------------------------


@dataclass(frozen=True)
class Result:
    """What `ensure` left: with *ok*, the certificate to serve; otherwise the
    `web.status` *problem* ("openssl" or "cert") and its *detail*. A
    certificate that was there is then still there, unless it was the last
    step that failed, the renames into place: `read_info` takes what that
    leaves for none, and the next `ensure` makes another."""

    ok: bool
    problem: str = ""
    detail: str = ""
    made: bool = False  # by this call: phones have a new certificate to trust
    cert: Path | None = None
    key: Path | None = None
    anchor: Path | None = None  # what a phone trusts; `sha256` is its
    sans: tuple[str, ...] = ()
    sha256: str = ""
    not_after: float = 0
    made_at: float = 0
    replaced: str = ""


def _found(directory: Path, info: dict, made: bool) -> Result:
    return Result(
        ok=True,
        made=made,
        cert=directory / CERT_FILE,
        key=directory / KEY_FILE,
        anchor=directory / ANCHOR_FILE,
        sans=tuple(info["sans"]),
        sha256=info["sha256"],
        not_after=info["not_after"],
        made_at=info["made"],
        replaced=info["replaced"],
    )


def ensure(
    webdir: str | os.PathLike,
    bind: object,
    names: str | Iterable[str],
    *,
    renew: bool = False,
    hostname: str | None = None,
    now: float | None = None,
) -> Result:
    """The certificate for *bind* and *names* in *webdir*, made when
    `needs_remake` says so or, with *renew*, whatever there is. Blocking (it
    runs openssl), and one call at a time per directory. ValueError for a
    *bind* that is no address; every other failure is a `Result`. An
    unspecified *bind* is every address the machine has."""
    directory = Path(webdir)
    address = webauth.parse_address(bind)
    every = address.version if address is not None and address.is_unspecified else 0
    if every:
        bind = webauth.machine_addresses(address)
    sans = wanted_sans(bind, names)
    now = time.time() if now is None else now
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        info = read_info(directory)
        if not renew and not needs_remake(info, sans, now, every):
            return _found(directory, info, made=False)
        if find_openssl() is None:
            return Result(ok=False, problem=PROBLEM_OPENSSL, detail="openssl is not installed")
        hostname = socket.gethostname() if hostname is None else hostname
        wanted = (bind, names, hostname, DAYS)
        try:
            return _make(directory, wanted, sans, now, every)
        finally:
            _drop_tmp(directory)
    except OSError as err:
        log.warning("webcert: no certificate in %s: %s", directory, err)
        return Result(ok=False, problem=PROBLEM_CERT, detail=str(err))


def _sign(directory: Path, wanted: tuple) -> tuple[bool, str]:
    """Make the authority and have it sign the certificate, both under their
    temporary names. The authority's key is this function's alone: it is written
    nowhere, and gone when it returns."""
    ok, detail, key = run_openssl(anchor_argv(*wanted, secrets.token_hex(16)), directory)
    if not ok:
        return False, detail
    ok, detail, _out = run_openssl(cert_argv(*wanted, secrets.token_hex(16)), directory, key)
    return ok, detail


def _make(directory: Path, wanted: tuple, sans: list[str], now: float, every: int) -> Result:
    _drop_tmp(directory)
    ok, detail = _sign(directory, wanted)
    if ok:
        ok, detail, _out = run_openssl(VERIFY_ARGV, directory)
    if not ok:
        return Result(ok=False, problem=PROBLEM_CERT, detail=detail)
    try:
        leaf, anchor = _read_der(directory / _CERT_TMP), _read_der(directory / _ANCHOR_TMP)
    except ValueError as err:
        return Result(ok=False, problem=PROBLEM_CERT, detail=str(err))
    if not is_anchor(anchor):
        log.warning("webcert: openssl made an authority that is not CA:TRUE, pathlen:0; not used")
        return Result(ok=False, problem=PROBLEM_CERT, detail="openssl did not make a CA:TRUE certificate")
    if not is_leaf(leaf):
        log.warning("webcert: openssl made a certificate that is not CA:FALSE; not used")
        return Result(ok=False, problem=PROBLEM_CERT, detail="openssl did not make a CA:FALSE certificate")
    os.chmod(directory / _KEY_TMP, 0o600)
    info = {
        "sans": sans,
        # Counted from before openssl ran, so never later than its own date.
        "not_after": int(now) + DAYS * 86400,
        "sha256": hashlib.sha256(anchor).hexdigest(),
        "leaf": hashlib.sha256(leaf).hexdigest(),
        "made": int(now),
        "replaced": _last_sha256(directory),
    }
    if every:
        info["every"] = every
    # The description first: whatever is cut short after it leaves a cert.json
    # that is not the certificates', which `read_info` takes for none, so files
    # that do not belong together are never served.
    write_json_atomic(directory / INFO_FILE, info)
    os.replace(directory / _KEY_TMP, directory / KEY_FILE)
    os.replace(directory / _CERT_TMP, directory / CERT_FILE)
    os.replace(directory / _ANCHOR_TMP, directory / ANCHOR_FILE)
    return _found(directory, info, made=True)


def _drop_tmp(directory: Path) -> None:
    for name in (_KEY_TMP, _CERT_TMP, _ANCHOR_TMP):
        (directory / name).unlink(missing_ok=True)


# -- for the phone ---------------------------------------------------------------------


def mobileconfig(der: bytes, hostname: str, bind: object) -> bytes:
    """An iOS configuration profile that installs *der*, the authority, as one to
    trust. Every identifier in it comes from the fingerprint, so another
    certificate is another profile, beside the old one and not over it."""
    digest = hashlib.sha256(der).hexdigest()
    identifier = f"com.episode6.collins.web.{digest[:16]}"
    display = f"Collins on {clean_hostname(hostname)} ({_address(bind)})"

    def ident(part: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{identifier}/{digest}/{part}")).upper()

    return plistlib.dumps(
        {
            "PayloadType": "Configuration",
            "PayloadVersion": 1,
            "PayloadIdentifier": identifier,
            "PayloadUUID": ident("profile"),
            "PayloadDisplayName": display,
            "PayloadContent": [
                {
                    "PayloadType": "com.apple.security.root",
                    "PayloadVersion": 1,
                    "PayloadIdentifier": f"{identifier}.certificate",
                    "PayloadUUID": ident("certificate"),
                    "PayloadDisplayName": display,
                    "PayloadCertificateFileName": "collins.crt",
                    "PayloadContent": der,
                }
            ],
        }
    )
