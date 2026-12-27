# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The web interface's certificate: one self-signed leaf, and no authority.

A phone trusts one certificate, valid for the address the service listens on
and unable to sign another (`CA:FALSE`), so that a stolen key can impersonate
that one address and nothing else (`~/specs/collins/mobile-web.md` §3.3, the
user's ruling). The price is that another address, another list of names, an
expiry or a renewal is another certificate, which every phone has to trust
again: `ensure` therefore makes one only for those four, and never because one
is merely close to its end.

A listener on every address (`*`) has one certificate for all the machine held
when it was made. An address the machine gets later is not in it and is no
reason for another, or each network a laptop joins would have every phone trust
a new one: the user renews it.

`ensure` runs `openssl` and blocks, so it is a worker thread's. The three files
of the web directory (`cert.key`, `cert.pem`, `cert.json`) are written under
temporary names and put in place together only once the new pair has been read
back, so an openssl that fails leaves the old one whole. The key never leaves the
directory (0700, the key 0600).

GTK-free, and no `gi` at all.
"""

from __future__ import annotations

import hashlib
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
CERT_FILE = "cert.pem"
INFO_FILE = "cert.json"
DEVICES_FILE = "devices.json"  # the phones paired under it: webauth.DeviceFile
_KEY_TMP = KEY_FILE + ".tmp"
_CERT_TMP = CERT_FILE + ".tmp"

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

# The whole of a basicConstraints extension that says CA:FALSE, as DER: the
# extension's id (2.5.29.19), critical, and an empty SEQUENCE.
_BASIC_CONSTRAINTS = bytes.fromhex("0603551d13")
_NOT_A_CA = _BASIC_CONSTRAINTS + bytes.fromhex("0101ff04023000")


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


def cert_argv(
    bind: object, names: str | Iterable[str], hostname: str, days: int, serial_hex: str
) -> list[str]:
    """The openssl arguments that make the pair, run in the web directory."""
    return [
        "req", "-x509", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
        "-sha256", "-days", str(int(days)), "-set_serial", f"0x{serial_hex}",
        "-keyout", _KEY_TMP, "-out", _CERT_TMP,
        "-subj", f"/CN={_addresses(bind)[0]}/O=Collins ({clean_hostname(hostname)})",
        "-addext", "basicConstraints=critical,CA:FALSE",
        "-addext", "keyUsage=critical,digitalSignature",
        "-addext", "extendedKeyUsage=serverAuth",
        "-addext", f"subjectAltName={','.join(wanted_sans(bind, names))}",
    ]


def needs_remake(cert_json: dict | None, sans: list[str], now: float, every: bool = False) -> bool:
    """Whether the certificate *cert_json* describes has to be replaced: there
    is none, it is for other names, or it has expired. Never for one that is
    merely about to (the user renews that, when their phones are at hand).
    With *every*, for a listener on every address, other addresses are no
    reason (the module docstring), unless it has none but loopback: it was made
    before there was a network."""
    if cert_json is None or now >= cert_json.get("not_after", 0):
        return True
    has = cert_json.get("sans", [])
    if not every:
        return sorted(has) != sorted(sans)
    if not cert_json.get("every") or _names_in(has) != _names_in(sans):
        return True
    return _ips_in(has) == _LOOPBACK_ALONE and _ips_in(sans) != _LOOPBACK_ALONE


_LOOPBACK_ALONE = {"IP:127.0.0.1"}


def _names_in(sans: list[str]) -> set[str]:
    return {san for san in sans if san.startswith("DNS:")}


def _ips_in(sans: list[str]) -> set[str]:
    return set(sans) - _names_in(sans)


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


def run_openssl(argv: list[str], cwd: str | os.PathLike) -> tuple[bool, str]:
    """Run openssl with *argv* in *cwd*: whether it worked, and the end of what
    it said on stderr. Blocking."""
    openssl = find_openssl()
    if openssl is None:
        return False, "openssl is not installed"
    try:
        done = subprocess.run(
            [openssl, *argv],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_OPENSSL_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as err:
        log.warning("webcert: openssl %s did not run: %s", argv[0], err)
        return False, str(err)[-_STDERR_TAIL:]
    tail = done.stderr.decode("utf-8", "replace").strip()[-_STDERR_TAIL:]
    if done.returncode != 0:
        log.warning("webcert: openssl %s failed (%s): %s", argv[0], done.returncode, tail)
    return done.returncode == 0, tail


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


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def read_info(webdir: str | os.PathLike) -> dict | None:
    """`cert.json`, what the certificate on disk was made for: `sans`,
    `not_after`, `sha256`, `made` (when; 0 in a file without it), and `replaced`, the fingerprint of
    the one before it ("" with none), and `every`, whether it is a listener's
    on every address. None when there is none, or it is
    not whole, or `cert.pem` beside it is not the certificate it describes."""
    directory = Path(webdir)
    try:
        info = json.loads((directory / INFO_FILE).read_text(encoding="utf-8"))
        der = der_from_pem((directory / CERT_FILE).read_text(encoding="ascii"))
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
    if info.get("sha256") != hashlib.sha256(der).hexdigest():
        return None
    return {
        "sans": sans,
        "not_after": not_after,
        "sha256": info["sha256"],
        "made": made if webauth.is_time(made) else 0,
        "replaced": info["replaced"] if _is_sha256(info.get("replaced")) else "",
        "every": info.get("every") is True,
    }


def _last_sha256(directory: Path) -> str:
    """The fingerprint phones may still trust: of the certificate on disk,
    whatever state the rest is in."""
    try:
        der = der_from_pem((directory / CERT_FILE).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return ""
    return hashlib.sha256(der).hexdigest()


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
    every = address is not None and address.is_unspecified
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
        argv = cert_argv(bind, names, hostname, DAYS, secrets.token_hex(16))
        try:
            return _make(directory, argv, sans, now, every)
        finally:
            _drop_tmp(directory)
    except OSError as err:
        log.warning("webcert: no certificate in %s: %s", directory, err)
        return Result(ok=False, problem=PROBLEM_CERT, detail=str(err))


def _make(directory: Path, argv: list[str], sans: list[str], now: float, every: bool) -> Result:
    _drop_tmp(directory)
    for args in (argv, ["x509", "-noout", "-fingerprint", "-sha256", "-in", _CERT_TMP]):
        ok, detail = run_openssl(args, directory)
        if not ok:
            return Result(ok=False, problem=PROBLEM_CERT, detail=detail)
    try:
        der = der_from_pem((directory / _CERT_TMP).read_text(encoding="ascii"))
    except ValueError as err:
        return Result(ok=False, problem=PROBLEM_CERT, detail=str(err))
    if not is_leaf(der):
        log.warning("webcert: openssl made a certificate that is not CA:FALSE; not used")
        return Result(ok=False, problem=PROBLEM_CERT, detail="openssl did not make a CA:FALSE certificate")
    os.chmod(directory / _KEY_TMP, 0o600)
    info = {
        "sans": sans,
        # Counted from before openssl ran, so never later than its own date.
        "not_after": int(now) + DAYS * 86400,
        "sha256": hashlib.sha256(der).hexdigest(),
        "made": int(now),
        "replaced": _last_sha256(directory),
    }
    if every:
        info["every"] = True
    # The description first: whatever is cut short after it leaves a cert.json
    # that is not cert.pem's, which `read_info` takes for no certificate, so a
    # key and a certificate that do not belong together are never served.
    write_json_atomic(directory / INFO_FILE, info)
    os.replace(directory / _KEY_TMP, directory / KEY_FILE)
    os.replace(directory / _CERT_TMP, directory / CERT_FILE)
    return _found(directory, info, made=True)


def _drop_tmp(directory: Path) -> None:
    for name in (_KEY_TMP, _CERT_TMP):
        (directory / name).unlink(missing_ok=True)


# -- for the phone ---------------------------------------------------------------------


def mobileconfig(der: bytes, hostname: str, bind: object) -> bytes:
    """An iOS configuration profile that installs the certificate as one to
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
                    # iOS's type for any certificate to trust, an authority's
                    # or not.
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
