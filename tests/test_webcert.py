# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The web interface's certificate (mobile-web spec §3.3): one self-signed
leaf for one address, never an authority, and made again only when it has to
be."""

import base64
import hashlib
import ipaddress
import json
import os
import plistlib
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from collins import clisetup, mcptools, webcert

BIND = "192.168.1.20"
NOW = 1_800_000_000.0
LIFE = 825 * 86400

# An openssl that notes what it was asked and answers from the environment:
# FAKE_FAIL names the subcommand that fails, FAKE_CA makes an authority. The
# certificate is no real one, only bytes the module looks at.
FAKE = f"""#!{sys.executable}
import base64, json, os, secrets, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps([os.getcwd(), args]) + "\\n")
if os.environ.get("FAKE_FAIL") == args[0]:
    if args[0] == "req":
        open(args[args.index("-keyout") + 1], "w").write("half a key")
    sys.stderr.write("x" * 600 + " no such curve\\n")
    sys.exit(1)
if args[0] == "req":
    constraints = "040530030101ff" if os.environ.get("FAKE_CA") else "04023000"
    der = secrets.token_bytes(40) + bytes.fromhex("0603551d130101ff" + constraints)
    body = base64.b64encode(der).decode()
    with open(args[args.index("-keyout") + 1], "w") as key:
        key.write("key of " + body)
    with open(args[args.index("-out") + 1], "w") as cert:
        cert.write("-----BEGIN CERTIFICATE-----\\n" + body + "\\n-----END CERTIFICATE-----\\n")
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """The fake openssl; calling it gives the argv of every run so far."""
    script, log = tmp_path / "openssl", tmp_path / "log"
    script.write_text(FAKE)
    script.chmod(0o755)
    log.write_text("")
    monkeypatch.setenv("COLLINS_OPENSSL", str(script))
    monkeypatch.setenv("FAKE_LOG", str(log))
    return lambda: [json.loads(line) for line in log.read_text().splitlines()]


@pytest.fixture
def web(tmp_path):
    return tmp_path / "data" / "web"


def files(directory):
    return {path.name: path.read_bytes() for path in directory.iterdir()}


# -- what is asked of openssl ----------------------------------------------------------


def test_the_command_is_the_spec_s():
    argv = webcert.cert_argv(BIND, "nas.lan box", "my-host", 825, "0f" * 16)
    assert argv == [
        "req", "-x509", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
        "-sha256", "-days", "825", "-set_serial", "0x" + "0f" * 16,
        "-keyout", "cert.key.tmp", "-out", "cert.pem.tmp",
        "-subj", "/CN=192.168.1.20/O=Collins (my-host)",
        "-addext", "basicConstraints=critical,CA:FALSE",
        "-addext", "keyUsage=critical,digitalSignature",
        "-addext", "extendedKeyUsage=serverAuth",
        "-addext", "subjectAltName=IP:192.168.1.20,DNS:nas.lan,DNS:box",
    ]


def test_nothing_here_makes_an_authority():
    argv = webcert.cert_argv("fd00::1", [], "h", 825, "1")
    assert "basicConstraints=critical,CA:FALSE" in argv and "keyUsage=critical,digitalSignature" in argv
    assert "CA:TRUE" not in " ".join(argv) and "-CA" not in argv
    names = [name for name in dir(webcert) if not name.startswith("_")]
    assert not [name for name in names if name.startswith("ca_") or "sign" in name or "fallback" in name]


def test_the_sans_are_the_address_and_the_names_that_are_names():
    assert webcert.wanted_sans(ipaddress.ip_address("fd00::A1"), []) == ["IP:fd00::a1"]
    names = "nas.lan bad_name a,IP:10.0.0.1 .x box " + "n" * 254
    assert webcert.wanted_sans(BIND, names) == ["IP:192.168.1.20", "DNS:nas.lan", "DNS:box"]
    assert len(webcert.wanted_sans(BIND, [f"n{n}" for n in range(20)])) == 9


@pytest.mark.parametrize(
    "bind", ["", "nas.lan", "192.168.1.0/24", "fd00::1%x,DNS:evil", "10.0.0.1/O=x", None]
)
def test_only_an_address_gets_into_an_argument(bind):
    for call in (
        lambda: webcert.wanted_sans(bind, []),
        lambda: webcert.cert_argv(bind, [], "h", 825, "1"),
        lambda: webcert.mobileconfig(b"der", "h", bind),
    ):
        with pytest.raises(ValueError):
            call()


def test_the_hostname_fits_a_subject():
    assert webcert.clean_hostname("my host/O=x+é.lan") == "myhostOx.lan"
    # "Collins (...)" is at most 64 characters, or openssl refuses the subject.
    assert webcert.clean_hostname("h" * 60) == "h" * 54
    argv = webcert.cert_argv(BIND, [], "h" * 60, 825, "1")
    organization = argv[argv.index("-subj") + 1].partition("/O=")[2]
    assert organization == f"Collins ({'h' * 54})" and len(organization) == 64
    assert webcert.clean_hostname("é ") == webcert.clean_hostname("") == "Collins"


# -- whether it has to be made again -----------------------------------------------------


def test_a_certificate_is_remade_for_three_reasons_alone():
    sans = ["IP:192.168.1.20", "DNS:box"]
    info = {"sans": sans, "not_after": NOW + LIFE, "sha256": "a" * 64}
    assert webcert.needs_remake(None, sans, NOW)
    assert webcert.needs_remake({}, sans, NOW)
    assert not webcert.needs_remake(info, sans, NOW)
    assert not webcert.needs_remake(info, sans[::-1], NOW)  # the same names
    assert webcert.needs_remake(info, ["IP:192.168.1.21", "DNS:box"], NOW)
    assert webcert.needs_remake(info, sans[:1], NOW)
    assert webcert.needs_remake(info, [*sans, "DNS:nas"], NOW)
    # Never merely near its end.
    assert not webcert.needs_remake(info, sans, NOW + LIFE - 1)
    assert webcert.needs_remake(info, sans, NOW + LIFE)


def test_a_certificate_is_made_once_and_then_found(fake, web):
    made = webcert.ensure(web, BIND, "box", hostname="my-host", now=NOW)
    assert made.ok and made.made and made.problem == "" and made.replaced == ""
    assert made.sans == ("IP:192.168.1.20", "DNS:box") and made.not_after == NOW + LIFE
    assert made.made_at == NOW
    assert (made.cert, made.key) == (web / "cert.pem", web / "cert.key")
    der = webcert.der_from_pem(made.cert.read_text())
    assert made.sha256 == hashlib.sha256(der).hexdigest()
    assert json.loads((web / "cert.json").read_text()) == {
        "sans": ["IP:192.168.1.20", "DNS:box"], "not_after": NOW + LIFE, "sha256": made.sha256,
        "made": NOW, "replaced": "",
    }
    (cwd, req), (_cwd, read_back) = fake()
    serial = req[req.index("-set_serial") + 1]
    assert cwd == str(web) and req == webcert.cert_argv(BIND, "box", "my-host", 825, serial[2:])
    assert len(serial) == 34 and int(serial, 16)
    assert read_back == ["x509", "-noout", "-fingerprint", "-sha256", "-in", "cert.pem.tmp"]

    before = files(web)
    assert set(before) == {"cert.key", "cert.pem", "cert.json"}
    found = webcert.ensure(web, BIND, "box", hostname="my-host", now=NOW + LIFE - 1)
    assert found.ok and not found.made and found.sha256 == made.sha256
    assert files(web) == before and len(fake()) == 2


def test_the_key_is_the_users_alone(fake, web):
    old = os.umask(0)
    try:
        web.mkdir(parents=True, mode=0o777)
        assert webcert.ensure(web, BIND, []).ok
    finally:
        os.umask(old)
    assert stat.S_IMODE(web.stat().st_mode) == 0o700
    assert stat.S_IMODE((web / "cert.key").stat().st_mode) == 0o600


def test_another_address_another_certificate_and_the_old_one_is_named(fake, web):
    first = webcert.ensure(web, BIND, [], now=NOW)
    second = webcert.ensure(web, "192.168.1.21", [], now=NOW + 5)
    assert second.made and second.replaced == first.sha256 != second.sha256 and second.made_at == NOW + 5
    # Still said when it is only found, and not of the first address again.
    assert webcert.ensure(web, "192.168.1.21", [], now=NOW + 9).replaced == first.sha256
    third = webcert.ensure(web, BIND, [], now=NOW + 10)
    assert third.replaced == second.sha256 and third.sha256 not in (first.sha256, second.sha256)


def test_a_description_from_before_made_reads_as_no_date(fake, web):
    webcert.ensure(web, BIND, [], now=NOW)
    info = json.loads((web / "cert.json").read_text())
    assert info.pop("made") == NOW
    (web / "cert.json").write_text(json.dumps(info))
    assert webcert.read_info(web)["made"] == 0
    found = webcert.ensure(web, BIND, [], now=NOW + 1)
    assert found.ok and not found.made and found.made_at == 0


@pytest.mark.parametrize("value", [10**400, -(10**400), float("inf"), True, "soon", None])
def test_a_time_that_is_none_is_no_crash(fake, web, value):
    webcert.ensure(web, BIND, [], now=NOW)
    info = json.loads((web / "cert.json").read_text())
    (web / "cert.json").write_text(json.dumps({**info, "made": value}))
    assert webcert.read_info(web)["made"] == 0
    (web / "cert.json").write_text(json.dumps({**info, "not_after": value}))
    assert webcert.read_info(web) is None
    assert webcert.ensure(web, BIND, [], now=NOW).made


def test_an_expired_one_and_a_renewed_one_are_made_again(fake, web):
    first = webcert.ensure(web, BIND, [], now=NOW)
    renewed = webcert.ensure(web, BIND, [], renew=True, now=NOW + 1)
    assert renewed.made and renewed.replaced == first.sha256
    again = webcert.ensure(web, BIND, [], now=renewed.not_after)
    assert again.made and again.replaced == renewed.sha256


@pytest.mark.parametrize("damage", ["cert.key", "cert.pem", "cert.json", "swapped", "garbled", "shape"])
def test_files_that_do_not_belong_together_are_no_certificate(fake, web, damage):
    first = webcert.ensure(web, BIND, [], now=NOW)
    if damage == "swapped":  # cut short between the description and the certificate
        other = "-----BEGIN CERTIFICATE-----\n" + base64.b64encode(b"other").decode()
        (web / "cert.pem").write_text(other + "\n-----END CERTIFICATE-----\n")
    elif damage == "garbled":
        (web / "cert.json").write_text("{")
    elif damage == "shape":
        info = json.loads((web / "cert.json").read_text())
        (web / "cert.json").write_text(json.dumps({**info, "not_after": "never"}))
    else:
        (web / damage).unlink()
    assert webcert.read_info(web) is None
    again = webcert.ensure(web, BIND, [], now=NOW + 1)
    assert again.ok and again.made and webcert.read_info(web)["sha256"] == again.sha256
    # What a phone may have trusted is what cert.pem held, whatever else broke.
    if damage in ("cert.key", "cert.json", "garbled", "shape"):
        assert again.replaced == first.sha256


@pytest.mark.parametrize("step", ["req", "x509"])
def test_a_failing_openssl_leaves_the_old_pair(fake, web, monkeypatch, step):
    first = webcert.ensure(web, BIND, [], now=NOW)
    before = files(web)
    monkeypatch.setenv("FAKE_FAIL", step)
    failed = webcert.ensure(web, "192.168.1.21", [], now=NOW)
    assert not failed.ok and failed.problem == "cert" and failed.cert is None
    assert failed.detail.endswith("no such curve") and len(failed.detail) == 500
    assert files(web) == before
    assert webcert.ensure(web, BIND, [], now=NOW).sha256 == first.sha256


def test_an_authority_is_never_put_in_place(fake, web, monkeypatch):
    webcert.ensure(web, BIND, [], now=NOW)
    before = files(web)
    monkeypatch.setenv("FAKE_CA", "1")
    refused = webcert.ensure(web, BIND, [], renew=True, now=NOW)
    assert not refused.ok and refused.problem == "cert" and "CA:FALSE" in refused.detail
    assert files(web) == before


def test_a_certificate_with_two_basic_constraints_is_no_leaf():
    no, yes = bytes.fromhex("0603551d130101ff04023000"), bytes.fromhex("0603551d130101ff040530030101ff")
    assert webcert.is_leaf(b"a" + no + b"b")
    assert not webcert.is_leaf(b"a" + no + yes)
    assert not webcert.is_leaf(yes) and not webcert.is_leaf(b"nothing said")


def test_no_openssl_is_its_own_problem(tmp_path, web, monkeypatch):
    monkeypatch.setenv("COLLINS_OPENSSL", str(tmp_path / "none"))
    missing = webcert.ensure(web, BIND, [])
    assert not missing.ok and missing.problem == "openssl" and "not installed" in missing.detail
    assert webcert.run_openssl(["version"], tmp_path) == (False, "openssl is not installed")


def test_a_directory_that_cannot_be_made_is_a_problem_and_no_crash(tmp_path, fake):
    (tmp_path / "file").write_text("")
    failed = webcert.ensure(tmp_path / "file" / "web", BIND, [])
    assert not failed.ok and failed.problem == "cert" and failed.detail


def test_openssl_is_looked_up_where_the_sessions_shells_look(tmp_path, monkeypatch):
    monkeypatch.delenv("COLLINS_OPENSSL", raising=False)
    own = tmp_path / "bin" / "openssl"
    own.parent.mkdir()
    own.write_text("#!/bin/sh\n")
    own.chmod(0o755)
    monkeypatch.setattr(clisetup, "_search_base", lambda: str(own.parent))
    assert webcert.find_openssl() == str(own)


def test_an_openssl_that_hangs_is_given_up_on(tmp_path, monkeypatch, fake):
    def hang(*_args, **kwargs):
        assert kwargs["stdin"] is subprocess.DEVNULL and "shell" not in kwargs
        raise subprocess.TimeoutExpired("openssl", kwargs["timeout"])

    monkeypatch.setattr(webcert.subprocess, "run", hang)
    ok, detail = webcert.run_openssl(["req"], tmp_path)
    assert not ok and "30" in detail


@pytest.mark.parametrize("app_id", [sorted(mcptools.STABLE_APP_IDS)[0], "com.example.Throwaway"])
@pytest.mark.parametrize("runtime", [True, False])
def test_the_directory_is_in_the_data_directory_whatever_the_id(monkeypatch, tmp_path, app_id, runtime):
    """And never in the runtime or the temp directory, where a throwaway id's
    MCP config is: every sandbox box is given the temp directory."""
    monkeypatch.delenv("COLLINS_WEB_DIR", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(webcert.Path, "home", classmethod(lambda _cls: webcert.Path("/home/someone")))
    if runtime:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    else:
        monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    webdir = webcert.web_dir(app_id)
    assert str(webdir) == f"/home/someone/.local/share/collins/{app_id}/web"
    for outside in (mcptools.runtime_dir(app_id), tempfile.gettempdir()):
        assert not webdir.is_relative_to(outside)


def test_a_relative_data_directory_is_ignored(monkeypatch, tmp_path):
    monkeypatch.delenv("COLLINS_WEB_DIR", raising=False)
    monkeypatch.setattr(webcert.Path, "home", classmethod(lambda _cls: tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", "data")
    assert webcert.web_dir("com.example.App") == tmp_path / ".local/share/collins/com.example.App/web"


def test_the_directory_follows_the_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("COLLINS_WEB_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert webcert.web_dir("com.example.App") == tmp_path / "collins" / "com.example.App" / "web"
    monkeypatch.setenv("COLLINS_WEB_DIR", str(tmp_path / "w"))
    assert webcert.web_dir("com.example.App") == tmp_path / "w"
    assert webcert.DEVICES_FILE == "devices.json"
    assert webcert.DEVICES_FILE not in (webcert.KEY_FILE, webcert.CERT_FILE, webcert.INFO_FILE)


# -- for the phone -------------------------------------------------------------------------


def test_the_fingerprint_reads_as_a_phone_shows_it():
    digest = hashlib.sha256(b"der").hexdigest().upper()
    assert webcert.fingerprint(b"der") == ":".join(digest[n:n + 2] for n in range(0, 64, 2))


def test_the_profile_carries_the_certificate():
    der = bytes(range(256))
    digest = hashlib.sha256(der).hexdigest()
    raw = webcert.mobileconfig(der, "my-host", BIND)
    profile = plistlib.loads(raw)
    assert profile["PayloadType"] == "Configuration" and profile["PayloadVersion"] == 1
    assert profile["PayloadIdentifier"] == f"com.episode6.collins.web.{digest[:16]}"
    assert profile["PayloadDisplayName"] == "Collins on my-host (192.168.1.20)"
    (payload,) = profile["PayloadContent"]
    assert payload["PayloadType"] == "com.apple.security.root" and payload["PayloadContent"] == der
    assert payload["PayloadUUID"] != profile["PayloadUUID"]
    assert payload["PayloadIdentifier"] != profile["PayloadIdentifier"]
    assert webcert.mobileconfig(der, "my-host", BIND) == raw  # the same one twice is one profile
    other = plistlib.loads(webcert.mobileconfig(der + b"x", "my-host", BIND))
    assert other["PayloadIdentifier"] != profile["PayloadIdentifier"]
    assert other["PayloadUUID"] != profile["PayloadUUID"]


# -- the real thing --------------------------------------------------------------------------


def handshake(result, trusted, address):
    """A TLS connection to *result*'s certificate served on *address*, by a
    client that trusts *trusted*'s and nothing else."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(result.cert, result.key)
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if trusted is not None:
        client.load_verify_locations(trusted.cert)
    with socket.create_server((address, 0)) as listener:

        def serve():
            try:
                with listener.accept()[0] as raw, server.wrap_socket(raw, server_side=True) as tls:
                    tls.sendall(b"hello")
            except OSError:  # the client refused us
                pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            with socket.create_connection(listener.getsockname(), timeout=60) as raw:
                with client.wrap_socket(raw, server_hostname=address) as tls:
                    return tls.recv(5)
        finally:
            thread.join(60)


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_the_real_openssl_makes_a_leaf_for_one_address(tmp_path, monkeypatch):
    monkeypatch.delenv("COLLINS_OPENSSL", raising=False)
    monkeypatch.setattr(clisetup, "_search_base", None)
    made = webcert.ensure(tmp_path / "a", "127.0.0.1", "nas.lan", hostname="h" * 60)
    assert made.ok, made.detail
    text = subprocess.run(
        ["openssl", "x509", "-in", made.cert, "-noout", "-text"], capture_output=True, text=True, check=True
    ).stdout
    assert text.count("Basic Constraints") == 1 and "CA:TRUE" not in text
    after = lambda line: text.split(line, 1)[1].splitlines()[1].strip()  # noqa: E731
    assert after("X509v3 Basic Constraints: critical") == "CA:FALSE"
    assert after("X509v3 Key Usage: critical") == "Digital Signature"
    assert after("X509v3 Extended Key Usage:") == "TLS Web Server Authentication"
    assert after("X509v3 Subject Alternative Name:") == "IP Address:127.0.0.1, DNS:nas.lan"
    assert "ecdsa-with-SHA256" in text and "prime256v1" in text
    end = subprocess.run(
        ["openssl", "x509", "-in", made.cert, "-noout", "-enddate", "-fingerprint", "-sha256"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert webcert.fingerprint(webcert.der_from_pem(made.cert.read_text())) in end
    # Our own date is never later than the certificate's.
    not_after = ssl.cert_time_to_seconds(end.splitlines()[0].partition("=")[2])
    assert 0 <= not_after - made.not_after < 600

    assert handshake(made, made, "127.0.0.1") == b"hello"
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(made, None, "127.0.0.1")
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(made, made, "127.0.0.2")  # trusted, and for another address
    other = webcert.ensure(tmp_path / "b", "127.0.0.1", [])
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(other, made, "127.0.0.1")
    v6 = webcert.ensure(tmp_path / "c", "fd00::1", [])
    assert v6.ok and v6.sans == ("IP:fd00::1",), v6.detail


def test_a_listener_on_every_address_has_one_certificate_for_them(fake, tmp_path, monkeypatch):
    held = []

    def ensure(*addresses, names=(), bind="::"):
        held[:] = [ipaddress.ip_address(address) for address in addresses]
        got = webcert.ensure(tmp_path / "web", bind, names, now=NOW)
        assert got.ok, got.detail
        return got

    monkeypatch.setattr(webcert.webauth, "machine_addresses", lambda _bind: list(held))
    ipv4 = ensure("192.168.1.20", "127.0.0.1", bind="0.0.0.0")
    made = ensure("192.168.1.20", "10.0.0.7", "127.0.0.1")
    assert ipv4.made and made.made  # IPv6 too is more than it was for
    assert not ensure("192.168.1.20", "127.0.0.1", bind="0.0.0.0").made
    assert made.sans == ("IP:192.168.1.20", "IP:10.0.0.7", "IP:127.0.0.1")
    # Another network, one gone, none at all: the phones keep what they trust.
    for addresses in (["10.9.9.9", "127.0.0.1"], ["10.0.0.7", "127.0.0.1"], ["127.0.0.1"]):
        assert not ensure(*addresses).made, addresses
    assert ensure("10.9.9.9", "127.0.0.1", names=["box"]).sans == ("IP:10.9.9.9", "IP:127.0.0.1", "DNS:box")
    # To one address and back, each has its own.
    assert webcert.ensure(tmp_path / "web", "10.9.9.9", [], now=NOW).sans == ("IP:10.9.9.9",)
    assert ensure("10.9.9.9", "127.0.0.1").made


def test_no_pure_module_of_the_web_interface_loads_gi():
    probe = (
        "import sys, collins.webauth, collins.webcert, collins.remotelink\n"
        "print([m for m in sys.modules if m.split('.')[0] == 'gi'])"
    )
    root = Path(webcert.__file__).resolve().parent.parent
    env = {"PYTHONPATH": str(root), "PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "[]", done.stderr
