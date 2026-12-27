# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Who may use the web interface (mobile-web spec §3.4): the allow list, the
listener's names, the paired devices, the pairing codes, the request rate."""

import errno
import hashlib
import ipaddress
import json
import os
import re
import socket
import stat
from pathlib import Path

import pytest

from collins import webauth

BIND = "192.168.1.20"
PHONE = "192.168.1.60"


def elsewhere(_addr):
    """An `own` for tests whose sources are all other machines."""
    return False


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


# -- the bind address ----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "10.0.0.1", "10.255.255.254", "172.16.0.1", "172.31.255.254", "192.168.1.20", "100.64.0.1",
        "100.127.255.254", "127.0.0.1", "127.0.0.2", "fd00::1", "fc00::1", "::1", " 192.168.1.20 ",
    ],
)
def test_a_private_address_can_be_listened_on(text):
    assert webauth.bind_allowed(text) == ipaddress.ip_address(text.strip())


@pytest.mark.parametrize(
    "text",
    [
        "", " ", "nas.local", "192.168.1.0/24", "192.168.1", "192.168.001.020",
        "8.8.8.8", "2606:4700::1111",  # public
        "172.15.255.255", "172.32.0.1", "100.63.255.255", "100.128.0.1", "fe00::1",  # just outside
        "**", "* 10.0.0.1", "::ffff:0.0.0.0",
        "224.0.0.1", "ff02::1", "169.254.1.1", "fe80::1", "255.255.255.255",
        "192.0.2.1", "198.18.0.1", "2001:db8::1",  # is_private says yes to these
        "::ffff:192.168.1.20", "fd00::1%eth0", "fe80::1%eth0",
    ],
)
def test_anything_else_cannot(text):
    assert webauth.bind_allowed(text) is None


def test_every_address_is_a_star_or_the_unspecified_one():
    for text, version in (("*", 6), (" * ", 6), ("::", 6), ("0.0.0.0", 4)):
        bind = webauth.bind_allowed(text)
        assert bind.is_unspecified and bind.version == version, text


FIB_TRIE = """Main:
  +-- 0.0.0.0/0 3 0 4
     |-- 127.0.0.0
        /8 host LOCAL
     |-- 127.0.0.1
        /32 host LOCAL
     |-- 10.0.0.0
        /24 link UNICAST
     |-- 10.0.0.7
        /32 host LOCAL
     |-- 10.0.0.255
        /32 link BROADCAST
"""
IF_INET6 = """00000000000000000000000000000001 01 80 10 80       lo
fd000000000000000000000000000007 02 40 00 80     eth0
fd000000000000000000000000000008 02 40 00 01     eth0
fd000000000000000000000000000009 02 40 00 20     eth0
not a line
"""


def test_the_machines_addresses_are_read_from_the_kernels_tables():
    assert webauth._ipv4_held(FIB_TRIE) == {ipaddress.ip_address(a) for a in ("127.0.0.1", "10.0.0.7")}
    # Neither the temporary one nor the deprecated.
    assert webauth._ipv6_held(IF_INET6) == {ipaddress.ip_address(a) for a in ("::1", "fd00::7")}


def test_the_default_routes_address_is_first_and_loopback_last(monkeypatch):
    held = {ipaddress.ip_address(a) for a in ("127.0.0.1", "10.0.0.7", "192.168.1.20", "169.254.1.1")}
    monkeypatch.setattr(webauth, "_ipv4_held", lambda _text: held)
    held6 = {ipaddress.ip_address(a) for a in ("::1", "fd00::7")}
    monkeypatch.setattr(webauth, "_ipv6_held", lambda _text: held6)
    monkeypatch.setattr(webauth, "_outgoing", lambda: ipaddress.ip_address("192.168.1.20"))

    def found(bind):
        return [str(address) for address in webauth.machine_addresses(ipaddress.ip_address(bind))]

    assert found("0.0.0.0") == ["192.168.1.20", "10.0.0.7", "127.0.0.1"]
    assert found("::") == ["192.168.1.20", "10.0.0.7", "fd00::7", "127.0.0.1", "::1"]
    monkeypatch.setattr(webauth, "_outgoing", lambda: None)
    assert found("0.0.0.0") == ["10.0.0.7", "192.168.1.20", "127.0.0.1"]


# -- the allow list ------------------------------------------------------------------


def nets(*texts):
    return [ipaddress.ip_network(text) for text in texts]


def test_an_allow_list_is_addresses_and_ranges_split_by_spaces_or_commas():
    assert webauth.parse_sources("192.168.1.60 192.168.2.0/24,fd00::/8 ,\n100.64.0.9") == nets(
        "192.168.1.60/32", "192.168.2.0/24", "fd00::/8", "100.64.0.9/32"
    )
    assert webauth.parse_sources("fd00::5") == nets("fd00::5/128")
    # An address with a prefix is the range around it.
    assert webauth.parse_sources("192.168.1.60/24") == nets("192.168.1.0/24")


def test_an_empty_list_is_nobody_and_not_a_mistake():
    assert webauth.parse_sources("") == [] and webauth.parse_sources(" , ") == []
    assert not webauth.source_allowed(PHONE, [], BIND, elsewhere)


@pytest.mark.parametrize(
    "bad",
    [
        "phone", "192.168.1.300", "192.168.1.0/33", "192.168.1.0/24/24", "**", "192.168.1.*",
        "8.8.8.8", "8.8.8.0/24", "2606:4700::/32",  # public
        "0.0.0.0/0", "::/0", "10.0.0.0/7", "192.168.0.0/15", "fc00::/6",  # wider than a private one
        "169.254.0.0/16", "fe80::/10", "224.0.0.0/4", "0.0.0.0", "192.0.2.0/24",
        "::ffff:192.168.1.60", "::ffff:0:0/96", "fd00::1%eth0", "fd00::1%eth0/64",
    ],
)
def test_one_bad_token_voids_the_whole_list(bad):
    assert webauth.parse_sources(bad) is None
    assert webauth.parse_sources(f"192.168.1.60 {bad} fd00::/8") is None


def test_a_star_is_everybody_but_the_machine_itself():
    everybody = webauth.parse_sources("*")
    own = Own("10.0.0.7")
    for addr in (PHONE, "8.8.8.8", "2606:4700::1111", "::ffff:8.8.8.8"):
        assert webauth.source_allowed(addr, everybody, "::", own), addr
    for addr in ("10.0.0.7", "127.0.0.1", "::1"):
        assert not webauth.source_allowed(addr, everybody, "::", own), addr
        assert webauth.source_allowed(addr, webauth.parse_sources(f"* {addr}"), "::", own), addr


def test_a_list_too_long_is_void():
    tokens = [f"10.0.0.{n}" for n in range(65)]
    assert len(webauth.parse_sources(" ".join(tokens[:64]))) == 64
    assert webauth.parse_sources(" ".join(tokens)) is None


def test_a_source_is_let_in_by_an_entry_that_covers_it():
    allowed = webauth.parse_sources("192.168.1.60 192.168.2.0/24 fd00:1::/64")
    for addr in (PHONE, "192.168.2.7", "fd00:1::7"):
        assert webauth.source_allowed(ipaddress.ip_address(addr), allowed, BIND, elsewhere), addr
        assert webauth.source_allowed(addr, allowed, ipaddress.ip_address(BIND), elsewhere), addr
    for addr in ("192.168.1.61", "192.168.3.1", "fd00:2::7", "8.8.8.8", "0.0.0.0", "::"):
        assert not webauth.source_allowed(addr, allowed, BIND, elsewhere), addr


def test_an_ipv4_mapped_source_is_the_address_it_carries():
    allowed = webauth.parse_sources("192.168.1.60")
    assert webauth.source_allowed("::ffff:192.168.1.60", allowed, BIND, elsewhere)
    assert not webauth.source_allowed("::ffff:192.168.1.61", allowed, BIND, elsewhere)
    # Not by the IPv6 private ranges, nor the other way round.
    assert not webauth.source_allowed("::ffff:192.168.1.60", nets("fc00::/7"), BIND, elsewhere)


@pytest.mark.parametrize(
    ("own", "bind", "ranges", "host"),
    [
        (BIND, BIND, "192.168.1.0/24", "192.168.1.20/32"),
        (BIND, BIND, "192.168.1.20/31", "192.168.1.20"),
        ("::ffff:192.168.1.20", BIND, "192.168.0.0/16", "192.168.1.20"),
        ("127.0.0.1", BIND, "127.0.0.0/8", "127.0.0.1"),
        ("127.0.0.9", BIND, "127.0.0.0/8 127.0.0.1", "127.0.0.9"),
        ("::ffff:127.0.0.1", BIND, "127.0.0.0/8", "127.0.0.1"),
        ("127.0.0.1", "127.0.0.1", "127.0.0.0/8", "127.0.0.1"),
        ("fd00::1", "fd00::1", "fd00::/64 fd00::/127", "fd00::1/128"),
        ("::1", "fd00::1", "fd00::/8", "::1"),
    ],
)
def test_the_machine_itself_is_let_in_by_its_own_entry_alone(own, bind, ranges, host):
    assert not webauth.source_allowed(own, webauth.parse_sources(ranges), bind, elsewhere)
    assert webauth.source_allowed(own, webauth.parse_sources(host), bind, elsewhere)
    assert webauth.source_allowed(own, webauth.parse_sources(f"{ranges} {host}"), bind, elsewhere)


def test_whatever_cannot_be_read_lets_nobody_in():
    allowed = webauth.parse_sources("192.168.1.0/24 fd00::/8")
    assert not webauth.source_allowed(PHONE, None, BIND, elsewhere)  # the list that did not parse
    for addr in (None, "", "phone", 3232235836, "fd00::1%eth0"):
        assert not webauth.source_allowed(addr, allowed, BIND, elsewhere), addr
    # Without the bind address, the machine itself could not be told apart.
    for bind in (None, "", "nas"):
        assert not webauth.source_allowed(PHONE, allowed, bind, elsewhere), bind


class Own:
    """An `own` that notes what it was asked."""

    def __init__(self, *held):
        self.held, self.asked = {ipaddress.ip_address(addr) for addr in held}, []

    def __call__(self, addr):
        self.asked.append(addr)
        return addr in self.held


@pytest.mark.parametrize(
    ("source", "bind", "ranges", "host"),
    [
        ("192.0.2.7", "192.0.2.1", ["192.0.2.0/24"], "192.0.2.7/32"),
        ("192.0.2.7", "192.0.2.1", ["192.0.2.6/31", "192.0.2.0/24"], "192.0.2.7/32"),
        ("::ffff:192.0.2.7", "192.0.2.1", ["192.0.2.0/24"], "192.0.2.7/32"),
        ("10.0.0.7", "192.0.2.1", ["10.0.0.0/8"], "10.0.0.7/32"),
        ("fd00::7", "fd00::1", ["fd00::/8"], "fd00::7/128"),
        ("fd00::7", "192.0.2.1", ["fd00::/8", "fd00::6/127"], "fd00::7/128"),
    ],
)
def test_any_address_the_machine_holds_is_the_machine_itself(source, bind, ranges, host):
    """A local process arrives from whichever of them it likes."""
    own = Own("192.0.2.7", "10.0.0.7", "fd00::7")
    assert not webauth.source_allowed(source, nets(*ranges), bind, own)
    plain = ipaddress.ip_address(source.removeprefix("::ffff:"))
    assert own.asked == [plain] and type(own.asked[0]) is type(plain)  # a mapped one unmapped
    assert webauth.source_allowed(source, nets(host), bind, own)
    assert webauth.source_allowed(source, nets(*ranges, host), bind, own)
    # The same address held by another machine is a phone like any other.
    assert webauth.source_allowed(source, nets(*ranges), bind, elsewhere)


def test_the_machine_is_asked_about_a_source_only_a_range_holds_and_no_other():
    own = Own()
    networks = nets("192.0.2.0/24", "10.0.0.7/32")
    assert not webauth.source_allowed("10.0.0.8", networks, "192.0.2.1", own)  # no entry holds it
    assert not webauth.source_allowed("fd00::7", networks, "192.0.2.1", own)
    assert webauth.source_allowed("10.0.0.7", networks, "192.0.2.1", own)  # listed by host
    assert own.asked == []
    assert webauth.source_allowed("192.0.2.9", networks, "192.0.2.1", own)
    assert own.asked == [ipaddress.ip_address("192.0.2.9")]


def test_a_question_that_fails_is_answered_itself():
    def broken(_addr):
        raise RuntimeError("no answer")

    assert not webauth.source_allowed("192.0.2.7", nets("192.0.2.0/24"), "192.0.2.1", broken)
    assert webauth.source_allowed("192.0.2.7", nets("192.0.2.0/24", "192.0.2.7/32"), "192.0.2.1", broken)
    with pytest.raises(TypeError):  # nobody forgets to say
        webauth.source_allowed("192.0.2.7", nets("192.0.2.0/24"), "192.0.2.1")


# -- which addresses the machine holds -----------------------------------------------------


def nonlocal_bind(family):
    try:
        return Path(f"/proc/sys/net/{family}/ip_nonlocal_bind").read_text().strip() == "1"
    except OSError:
        return False


def has_ipv6():
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


def test_the_kernel_knows_its_own_ipv4_addresses():
    for addr in ("127.0.0.1", "127.0.0.9", "::ffff:127.0.0.1", ipaddress.ip_address("127.0.0.1")):
        assert webauth.address_is_own(addr), addr
    if nonlocal_bind("ipv4"):
        pytest.skip("ip_nonlocal_bind is on")
    assert not webauth.address_is_own("192.0.2.1")
    assert not webauth.address_is_own("::ffff:192.0.2.1")


@pytest.mark.skipif(not has_ipv6(), reason="needs IPv6")
def test_the_kernel_knows_its_own_ipv6_addresses():
    assert webauth.address_is_own("::1")
    if nonlocal_bind("ipv6"):
        pytest.skip("ip_nonlocal_bind is on")
    assert not webauth.address_is_own("2001:db8::1")


@pytest.mark.parametrize("addr", [None, "", "phone", "192.168.1.0/24", 7, "fd00::1%eth0", "::1%lo"])
def test_what_is_no_address_is_taken_for_our_own(addr):
    assert webauth.address_is_own(addr)


@pytest.mark.parametrize(
    ("addr", "bound", "family"),
    [
        ("10.0.0.7", ("10.0.0.7", 0), socket.AF_INET),
        ("::ffff:10.0.0.7", ("10.0.0.7", 0), socket.AF_INET),
        ("fd00::7", ("fd00::7", 0), socket.AF_INET6),
    ],
)
@pytest.mark.parametrize(
    ("fails", "own"),
    [(None, True), (errno.EADDRNOTAVAIL, False), (errno.EACCES, True), (errno.EINVAL, True)],
)
def test_the_probe_is_one_bind_and_only_not_available_is_no(monkeypatch, addr, bound, family, fails, own):
    calls = []

    class Probe:
        def __init__(self, *args):
            calls.append(("socket", *args))

        def bind(self, address):
            calls.append(("bind", address))
            if fails is not None:
                raise OSError(fails, "no")

        def close(self):
            calls.append(("close",))

        # Anything else (setsockopt, a connect) is an AttributeError here.

    monkeypatch.setattr(webauth.socket, "socket", Probe)
    assert webauth.address_is_own(addr) is own
    assert calls == [("socket", family, socket.SOCK_DGRAM), ("bind", bound), ("close",)]


@pytest.mark.parametrize("number", [errno.EMFILE, errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL])
def test_a_probe_that_cannot_be_made_says_our_own(monkeypatch, number):
    def none_left(*_args):
        raise OSError(number, "no")

    monkeypatch.setattr(webauth.socket, "socket", none_left)
    assert webauth.address_is_own("10.0.0.7")


# -- Host ----------------------------------------------------------------------------


def test_the_host_is_the_bind_or_a_name_with_the_port():
    names = "nas.lan Collins"
    for header in ("192.168.1.20:7443", "nas.lan:7443", "NAS.Lan:7443", "collins:7443"):
        assert webauth.host_allowed(header, BIND, 7443, names), header
    for header in (
        None, "", "192.168.1.20", "192.168.1.20:7444", "192.168.1.20:07443", "192.168.1.21:7443",
        "nas.lan", "nas.lan.:7443", "other.lan:7443", "x.nas.lan:7443", "192.168.1.20:7443, evil:7443",
        "nas.lan:7443@evil", " nas.lan:7443", "\u212aollins:7443",
    ):
        assert not webauth.host_allowed(header, BIND, 7443, names), header
    assert not webauth.host_allowed("nas.lan:7443", BIND, 7443, "")


def test_an_ipv6_host_is_in_brackets():
    bind = ipaddress.ip_address("fd00::a1")
    assert webauth.host_allowed("[fd00::a1]:7443", bind, 7443, [])
    assert webauth.host_allowed("[FD00::A1]:7443", bind, 7443, [])
    for header in ("fd00::a1:7443", "[fd00::a1]", "[fd00::a2]:7443"):
        assert not webauth.host_allowed(header, bind, 7443, []), header


def test_the_names_are_the_valid_ones_whichever_way_they_come():
    text = "nas.lan bad_name a..b .x x. a,b nas.lan IP:10.0.0.1 " + "n" * 254 + " box"
    assert webauth.valid_names(text) == ["nas.lan", "box"]
    assert webauth.valid_names(["nas.lan", "a b", "box\n", ""]) == ["nas.lan"]
    assert webauth.valid_names("Nas.lan box nas.LAN BOX") == ["Nas.lan", "box"]  # one name, one place
    assert webauth.valid_names(" ".join(f"n{n}" for n in range(12))) == [f"n{n}" for n in range(8)]
    # A name that is none is no Host either.
    assert not webauth.host_allowed("bad_name:7443", BIND, 7443, text)


# -- devices -------------------------------------------------------------------------


@pytest.fixture
def book():
    rows = {}

    def write(device_id, row):
        writes.append(device_id)
        if row is None:
            rows.pop(device_id)
        else:
            rows[device_id] = row

    writes = []
    clock = Clock()
    made = webauth.DeviceBook(lambda: rows, write, clock)
    made.rows, made.writes, made.clock = rows, writes, clock
    return made


PORT = 7443
NAME = "__Host-collins_web_7443"


def cookie(device_id, token, port=PORT):
    return f"__Host-collins_web_{port}={device_id}.{token}"


def test_a_paired_device_is_known_by_its_cookie_and_only_the_hash_is_kept(book):
    device_id, token = book.pair("Pixel", PHONE)
    assert re.fullmatch("[0-9a-f]{16}", device_id) and len(token) == 43
    assert book.rows == {
        device_id: {
            "name": "Pixel", "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
            "created": 1_000_000.0, "last_seen": 1_000_000.0, "source": PHONE,
        }
    }
    assert token not in repr(book.rows)
    assert webauth.clean_devices(book.rows) == book.rows  # its file keeps it whole
    assert book.check(cookie(device_id, token), PORT) == device_id
    assert book.check(f"theme=dark; {cookie(device_id, token)}; a=b", PORT) == device_id


def test_a_wrong_token_or_an_unknown_device_is_nobody(book):
    device_id, token = book.pair("Pixel", PHONE)
    other_id, other_token = book.pair("Tablet", PHONE)
    assert device_id != other_id and token != other_token
    assert book.check(cookie(device_id, other_token), PORT) is None
    assert book.check(cookie(device_id, "A" * 43), PORT) is None
    assert book.check(cookie("0" * 16, token), PORT) is None
    assert book.check(cookie(device_id, book.rows[device_id]["token_sha256"][:43]), PORT) is None
    assert book.revoke(device_id) and not book.revoke(device_id)
    assert book.check(cookie(device_id, token), PORT) is None
    assert book.check(cookie(other_id, other_token), PORT) == other_id


def test_a_malformed_cookie_is_nobody(book):
    device_id, token = book.pair("Pixel", PHONE)
    good = cookie(device_id, token)
    for header in (
        None, "", ";", NAME, f"{NAME}=", f"{NAME}={device_id}",
        f"{NAME}={token}", good + "x", good + ".", good + "\n", good[:-1],
        f"collins_web={device_id}.{token}", good.lower(), f'{NAME}="{device_id}.{token}"',
        cookie(device_id.upper() + "g", token), cookie(device_id, "é" * 43),
        # Two of them: nobody can say which one the browser holds for us.
        f"{good}; {good}", f"{cookie('0' * 16, 'A' * 43)}; {good}",
    ):
        assert book.check(header, PORT) is None, header
    assert webauth.parse_cookie(good, PORT) == (device_id, token)


def test_the_cookie_is_bound_to_this_host_and_out_of_reach_of_scripts():
    pair, *attributes = webauth.cookie_header("0" * 16, "t" * 43, 7443).split("; ")
    assert pair == f"__Host-collins_web_7443={'0' * 16}.{'t' * 43}"
    assert set(attributes) == {"Secure", "HttpOnly", "SameSite=Strict", "Path=/", "Max-Age=31536000"}
    pair, *attributes = webauth.cleared_cookie_header(7443).split("; ")
    assert pair == "__Host-collins_web_7443="
    assert set(attributes) == {"Secure", "HttpOnly", "SameSite=Strict", "Path=/", "Max-Age=0"}


def test_another_ports_cookie_is_not_ours(book):
    """A browser keeps cookies per host: two services on one address see each
    other's."""
    device_id, token = book.pair("Pixel", PHONE)
    ours, theirs = cookie(device_id, token), cookie("0" * 16, "A" * 43, 7444)
    assert webauth.cookie_name(7444) == "__Host-collins_web_7444"
    assert book.check(f"{theirs}; {ours}", PORT) == book.check(f"{ours}; {theirs}", PORT) == device_id
    assert book.check(theirs, PORT) is None
    # Ours under another port's name is not ours, nor under none.
    assert book.check(cookie(device_id, token, 7444), PORT) is None
    assert book.check(ours, 7444) is None and book.check(ours, 744) is None
    assert book.check(f"__Host-collins_web={device_id}.{token}", PORT) is None


def test_the_21st_device_is_refused(book):
    ids = [book.pair(f"Phone {n}", PHONE)[0] for n in range(20)]
    assert len(set(ids)) == 20
    with pytest.raises(webauth.TooManyDevices):
        book.pair("One more", PHONE)
    assert len(book.rows) == 20
    book.revoke(ids[0])
    assert book.pair("One more", PHONE)[0] in book.rows


def test_last_seen_is_written_once_an_hour(book):
    device_id, _token = book.pair("Pixel", PHONE)
    paired = dict(book.rows[device_id])
    del book.writes[:]
    book.clock.now += 3599
    book.touch(device_id)
    assert book.writes == []
    book.clock.now += 1
    book.touch(device_id)
    book.touch(device_id)
    assert book.writes == [device_id]
    # Nothing else of the row moves: created and source are the pairing's.
    assert book.rows[device_id] == {**paired, "last_seen": book.clock.now}
    book.clock.now -= 86400  # the clock was set back
    book.touch(device_id)
    book.touch(device_id)
    assert book.writes == [device_id] * 2
    book.touch("0" * 16)  # nobody
    assert book.writes == [device_id] * 2


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Pixel", "Pixel"), ("  Pixel 9\n", "Pixel 9"), ("a\x00b\x1b[31m\x7f\x9b", "ab[31m"), ("", "Phone"),
        (" \t\n", "Phone"), ("\x00", "Phone"), ("x" * 65, "x" * 64), ("  " + "x" * 70, "x" * 64),
        ("Zoë's 📱", "Zoë's 📱"), ("<b>&", "<b>&"), ("a\ud800b", "ab"),
        ("a\u202eb\u200bc\u2028d\u2029e\ufefff\u2066g", "abcdefg"), ("\u202e\u200b", "Phone"),
    ],
)
def test_a_device_name_is_cleaned(book, text, name):
    assert webauth.clean_name(text) == name
    assert book.rows[book.pair(text, PHONE)[0]]["name"] == name


def test_the_table_read_from_disk_keeps_only_whole_rows():
    good = {"name": "Pixel", "token_sha256": "a" * 64, "created": 1.0, "last_seen": 2.0, "source": PHONE}
    raw = {
        "0" * 16: {**good, "extra": "dropped"},
        "1" * 16: {**good, "token_sha256": "a" * 63},
        "2" * 16: {**good, "token_sha256": "A" * 64},
        "3" * 16: {**good, "created": float("nan")},
        "a" * 16: {**good, "created": 10**400},
        "b" * 16: {**good, "last_seen": -(10**400)},
        "4" * 16: {**good, "last_seen": True},
        "5" * 16: {**good, "name": None},
        "6" * 16: {k: v for k, v in good.items() if k != "source"},
        "7" * 16: "row",
        "nope": good,
        "8" * 16: {**good, "name": "\x00", "source": "somewhere"},
        "9" * 16: {**good, "source": f"::ffff:{PHONE}"},
    }
    assert webauth.clean_devices(raw) == {
        "0" * 16: good, "8" * 16: {**good, "name": "Phone", "source": ""}, "9" * 16: good,
    }
    assert webauth.clean_devices([good]) == {} and webauth.clean_devices(None) == {}
    assert len(webauth.clean_devices({f"{n:016x}": good for n in range(30)})) == 20


# -- the file they are kept in -------------------------------------------------------------


ROW = {"name": "Pixel", "token_sha256": "a1" * 32, "created": 5.0, "last_seen": 6.0, "source": PHONE}
ONE, TWO = "1" * 16, "2" * 16


def full_disk(*_args):
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.fixture
def path(tmp_path):
    return tmp_path / "devices.json"


def test_the_devices_file_is_kept_for_the_next_service(path):
    devices = webauth.DeviceFile(path)
    assert devices.read() == {} and not path.exists()  # reading makes nothing
    old = os.umask(0)
    try:
        devices.write(ONE, {**ROW, "extra": "dropped"})
    finally:
        os.umask(old)
    devices.write(TWO, ROW)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [entry.name for entry in path.parent.iterdir()] == ["devices.json"]
    assert json.loads(path.read_text()) == {ONE: ROW, TWO: ROW}
    assert webauth.DeviceFile(path).read() == devices.read() == {ONE: ROW, TWO: ROW}
    devices.read()[ONE]["name"] = "Mine"  # what is handed out is a copy
    devices.read().clear()
    assert devices.read() == {ONE: ROW, TWO: ROW}
    devices.write(ONE, None)
    assert ONE not in path.read_text() and webauth.DeviceFile(path).read() == {TWO: ROW}


@pytest.mark.parametrize("content", [b"", b"{", b"[]", b"null", b"\xff\xfe", b"[" * 100_000, b'{"1": {}}'])
def test_a_devices_file_that_cannot_be_read_is_no_devices(path, content):
    path.write_bytes(content)
    devices = webauth.DeviceFile(path)
    assert devices.read() == {}
    devices.write(ONE, ROW)
    assert webauth.DeviceFile(path).read() == {ONE: ROW}


def test_the_devices_file_is_written_only_for_a_change(path, monkeypatch):
    devices = webauth.DeviceFile(path)
    devices.write(ONE, ROW)
    writes, replace = [], os.replace
    monkeypatch.setattr(webauth.os, "replace", lambda *args: writes.append(args) or replace(*args))
    devices.write(ONE, dict(ROW))
    devices.write(TWO, None)
    assert writes == []
    devices.write(ONE, {**ROW, "last_seen": 7.0})
    assert len(writes) == 1


@pytest.mark.parametrize(
    "row", [{}, {"name": "Pixel"}, {**ROW, "token_sha256": "the token"}, {**ROW, "source": None},
            {**ROW, "created": 10**400}],
)
def test_a_row_that_is_not_whole_changes_nothing(path, row):
    devices = webauth.DeviceFile(path)
    devices.write(ONE, ROW)
    for device_id in (ONE, TWO):
        with pytest.raises(ValueError):
            devices.write(device_id, row)
    with pytest.raises(ValueError):
        devices.write("nope", ROW)
    assert devices.read() == webauth.DeviceFile(path).read() == {ONE: ROW}


def test_a_revoke_holds_when_it_cannot_be_written(path, monkeypatch):
    devices = webauth.DeviceFile(path)
    book = webauth.DeviceBook(devices.read, devices.write)
    device_id, token = book.pair("Pixel", PHONE)
    other_id, _token = book.pair("Tablet", PHONE)
    with monkeypatch.context() as broken:
        broken.setattr(webauth.os, "replace", full_disk)
        with pytest.raises(OSError):
            book.revoke(device_id)
    assert book.check(cookie(device_id, token), PORT) is None
    assert [entry.name for entry in path.parent.iterdir()] == ["devices.json"]
    # It is still on disk, until the next write of any kind.
    assert device_id in webauth.DeviceFile(path).read()
    devices.write(device_id, None)
    assert set(webauth.DeviceFile(path).read()) == {other_id}


def test_revoking_them_all_is_one_write_and_holds_when_it_fails(path, monkeypatch):
    devices = webauth.DeviceFile(path)
    book = webauth.DeviceBook(devices.read, devices.write)
    paired = [book.pair(name, PHONE) for name in ("Pixel", "Tablet")]
    with monkeypatch.context() as broken:
        broken.setattr(webauth.os, "replace", full_disk)
        with pytest.raises(OSError):
            book.revoke_all()
    assert not any(book.check(cookie(*device), PORT) for device in paired) and devices.read() == {}
    assert len(webauth.DeviceFile(path).read()) == 2
    # Asked again, there is nobody left to revoke and it is written.
    assert book.revoke_all() == 0 and webauth.DeviceFile(path).read() == {}
    paired = [book.pair(name, PHONE) for name in ("Pixel", "Tablet")]
    assert book.revoke_all() == 2 and webauth.DeviceFile(path).read() == {} and book.revoke_all() == 0


def test_a_revoke_asked_again_is_written_again(path, monkeypatch):
    devices = webauth.DeviceFile(path)
    book = webauth.DeviceBook(devices.read, devices.write, pending=devices.pending)
    one, two = (book.pair(name, PHONE)[0] for name in ("Pixel", "Tablet"))
    with monkeypatch.context() as broken:
        broken.setattr(webauth.os, "replace", full_disk)
        for _again in range(2):
            with pytest.raises(OSError):
                book.revoke(one)
            assert devices.pending() == {one}
        assert not book.revoke("0" * 16)  # another id is nobody's all the same
    assert book.revoke(one) and not devices.unsaved
    assert set(webauth.DeviceFile(path).read()) == {two}
    assert not book.revoke(one)  # it is saved: there is no such device


def test_unsaved_is_somebody_out_whom_the_file_still_lists(path, monkeypatch):
    clock = Clock()
    devices = webauth.DeviceFile(path)
    assert not devices.unsaved  # nothing read yet
    book = webauth.DeviceBook(devices.read, devices.write, clock)
    one, two = (book.pair(name, PHONE)[0] for name in ("Pixel", "Tablet"))
    devices = webauth.DeviceFile(path)  # as the next service finds it
    book = webauth.DeviceBook(devices.read, devices.write, clock)
    with monkeypatch.context() as broken:
        broken.setattr(webauth.os, "replace", full_disk)
        # Neither a stamp nor a pairing that failed lets anybody back in.
        clock.now += 3600
        book.touch(one)
        with pytest.raises(OSError):
            book.pair("Third", PHONE)
        assert not devices.unsaved
        with pytest.raises(OSError):
            book.revoke(one)
        assert devices.unsaved
        with pytest.raises(OSError):
            devices.save()
        assert devices.unsaved
    third, _token = book.pair("Third", PHONE)  # any write that works saves the revoke
    assert not devices.unsaved and set(webauth.DeviceFile(path).read()) == {two, third}


def test_a_revoke_is_saved_by_itself_or_the_file_goes(path, monkeypatch):
    devices = webauth.DeviceFile(path)
    book = webauth.DeviceBook(devices.read, devices.write)
    one, two = (book.pair(name, PHONE)[0] for name in ("Pixel", "Tablet"))
    with monkeypatch.context() as broken:
        broken.setattr(webauth.os, "replace", full_disk)
        with pytest.raises(OSError):
            book.revoke(one)
    devices.save()
    assert not devices.unsaved and set(webauth.DeviceFile(path).read()) == {two}
    devices.discard()
    assert list(path.parent.iterdir()) == [] and devices.read() == webauth.DeviceFile(path).read() == {}
    devices.discard()  # gone already is as good


def test_no_token_is_handed_out_for_a_device_not_on_disk(path, monkeypatch):
    devices = webauth.DeviceFile(path)
    book = webauth.DeviceBook(devices.read, devices.write)
    book.pair("Tablet", PHONE)
    before = devices.read()
    with monkeypatch.context() as broken:
        broken.setattr(webauth.os, "replace", full_disk)
        with pytest.raises(OSError):
            book.pair("Pixel", PHONE)
        assert devices.read() == before
    with pytest.raises(ValueError):
        book.pair("Pixel", None)
    assert devices.read() == webauth.DeviceFile(path).read() == before


def test_a_stamp_that_cannot_be_written_refuses_nobody(path, monkeypatch):
    clock = Clock()
    devices = webauth.DeviceFile(path)
    book = webauth.DeviceBook(devices.read, devices.write, clock)
    device_id, token = book.pair("Pixel", PHONE)
    clock.now += 3600
    monkeypatch.setattr(webauth.os, "replace", full_disk)
    book.touch(device_id)
    assert book.check(cookie(device_id, token), PORT) == device_id


def test_a_paired_device_survives_a_restart_with_its_hash_alone_on_disk(path):
    devices = webauth.DeviceFile(path)
    device_id, token = webauth.DeviceBook(devices.read, devices.write).pair("Pixel", PHONE)
    assert token not in path.read_text()
    again = webauth.DeviceFile(path)
    assert webauth.DeviceBook(again.read, again.write).check(cookie(device_id, token), PORT) == device_id


# -- CSRF ------------------------------------------------------------------------------


def test_the_csrf_field_is_the_tokens_own():
    field = webauth.csrf_for("token-a")
    assert re.fullmatch("[0-9a-f]{32}", field) and field == webauth.csrf_for("token-a")
    assert webauth.csrf_matches("token-a", field)
    for wrong in (None, "", field[:-1], field.upper(), webauth.csrf_for("token-b"), "é", "\ud800"):
        assert not webauth.csrf_matches("token-a", wrong), wrong


# -- pairing codes -----------------------------------------------------------------------


@pytest.fixture
def codes():
    clock, locks = Clock(), []
    made = webauth.PairingCodes(locks.append, clock)
    made.clock, made.locks = clock, locks
    return made


def fail(codes, times, source=PHONE):
    for _ in range(times):
        assert not codes.redeem("wrong", source)


def test_a_code_is_eight_characters_nobody_misreads():
    minted = {webauth.PairingCodes().mint() for _ in range(50)}
    assert len(minted) == 50
    assert all(re.fullmatch("[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}", code) for code in minted)


@pytest.mark.parametrize(
    "text, shown",
    [("7k3m9qxv", "7K3M-9QXV"), (" 7K3M-9QXV ", "7K3M-9QXV"), ("oiL0-0000", "0110-0000"),
     ("7K3M-9QX", ""), ("7K3M-9QXVV", ""), ("7K3M-9QXU", ""), ("", ""), ("7K3M-9QX<", "")],
)  # fmt: skip
def test_a_code_is_shown_in_one_way_or_not_at_all(text, shown):
    assert webauth.shown_code(text) == shown


def test_a_code_is_used_once(codes):
    code = codes.mint()
    assert codes.redeem(code, PHONE)
    assert not codes.redeem(code, PHONE)


def test_a_code_is_folded_as_people_type_it(codes, monkeypatch):
    drawn = iter("10AB1Z01" * 5)
    monkeypatch.setattr(webauth.secrets, "choice", lambda _alphabet: next(drawn))
    for typed in ("10AB-1Z01", "10ab1z01", " ioab-lzol ", "IOAB LZOI", "1-0-A-B-1-Z-0-1\r\n"):
        assert codes.mint() == "10AB-1Z01"
        assert codes.redeem(typed, PHONE), typed


@pytest.mark.parametrize("typed", ["", "-", "é", "\ud800", "0" * 40000, "UUUU-UUUU"])
def test_what_is_no_code_is_a_wrong_one(codes, typed):
    code = codes.mint()
    assert not codes.redeem(typed, PHONE)
    assert codes.redeem(code, PHONE)


def test_a_code_dies_after_ten_minutes(codes):
    early, late = codes.mint(), codes.mint()
    codes.clock.now += 599
    assert codes.redeem(early, PHONE)
    codes.clock.now += 1
    assert not codes.redeem(late, PHONE)


def test_a_fourth_code_drops_the_oldest(codes):
    first, second, third, fourth = (codes.mint() for _ in range(4))
    assert not codes.redeem(first, PHONE)
    assert all(codes.redeem(code, PHONE) for code in (second, third, fourth))


def test_ten_wrong_codes_pause_pairing_and_say_so_once(codes):
    code = codes.mint()
    fail(codes, 9, "192.168.1.61")
    assert not codes.locked() and codes.locks == []
    fail(codes, 1)
    assert codes.locked() and codes.locks == [PHONE]
    # Neither the code that was live nor one minted since.
    fresh = codes.mint()
    assert not codes.redeem(code, PHONE) and not codes.redeem(fresh, PHONE)
    # Tries during the lock neither lengthen it nor announce it again.
    codes.clock.now += 599
    fail(codes, 30)
    assert codes.locked() and codes.locks == [PHONE]
    codes.clock.now += 1
    assert not codes.locked()
    assert not codes.redeem(code, PHONE)  # voided, and nine tries left
    assert codes.redeem(codes.mint(), PHONE)
    fail(codes, 8)
    assert not codes.locked()
    fail(codes, 1, "192.168.1.62")
    assert codes.locked() and codes.locks == [PHONE, "192.168.1.62"]


def test_a_lock_is_ten_minutes_however_many_try_meanwhile(codes):
    assert codes.locked_for() == 0
    fail(codes, 10)
    assert codes.locked_for() == 600
    codes.clock.now += 100.5
    late = codes.mint()
    assert codes.locked_for() == 500  # 499.5, rounded up
    assert not codes.redeem(late, PHONE)  # the right one, too early
    fail(codes, 50)
    codes.clock.now += 499
    assert codes.locked_for() == 1 and codes.locked()
    fail(codes, 9)
    codes.clock.now += 0.5
    assert codes.locked_for() == 0 and not codes.locked()
    # None of those counts towards the next, and the code has lived meanwhile.
    fail(codes, 9)
    assert not codes.locked() and codes.redeem(late, PHONE)
    fail(codes, 1)
    assert codes.locked_for() == 600 and codes.locks == [PHONE, PHONE]


def test_the_wrong_codes_counted_are_those_of_ten_minutes(codes):
    fail(codes, 9)
    codes.clock.now += 600
    fail(codes, 9)
    assert not codes.locked()
    codes.clock.now += 599
    fail(codes, 1)
    assert codes.locked()


def test_a_right_code_does_not_forgive_the_wrong_ones(codes):
    fail(codes, 9)
    assert codes.redeem(codes.mint(), PHONE)
    fail(codes, 1)
    assert codes.locked()


# -- the request rate ----------------------------------------------------------------------


def test_a_bucket_gives_twenty_a_second():
    clock = Clock()
    bucket = webauth.TokenBucket(clock=clock)
    assert [bucket.take() for _ in range(21)] == [True] * 20 + [False]
    clock.now += 0.5
    assert [bucket.take() for _ in range(11)] == [True] * 10 + [False]
    clock.now += 3600  # no more saved up than a second's worth
    assert [bucket.take() for _ in range(21)] == [True] * 20 + [False]
    clock.now -= 10
    assert not bucket.take()


def test_a_bucket_can_hold_more_than_a_seconds_worth():
    clock = Clock()
    bucket = webauth.TokenBucket(2, clock, burst=10)
    assert [bucket.take() for _ in range(11)] == [True] * 10 + [False]
    clock.now += 1
    assert [bucket.take() for _ in range(3)] == [True] * 2 + [False]
    clock.now += 3600
    assert [bucket.take() for _ in range(11)] == [True] * 10 + [False]


def test_every_source_has_its_own_bucket_and_the_map_is_bounded():
    clock = Clock()
    buckets = webauth.SourceBuckets(rate=1, clock=clock)
    assert buckets.take(PHONE) and not buckets.take(PHONE)
    assert not buckets.take(f"::ffff:{PHONE}")  # the same one
    assert buckets.take("192.168.1.61")
    for n in range(254):
        assert buckets.take(f"10.0.0.{n}")
    assert len(buckets) == 256
    assert not buckets.take(PHONE)  # still here, and now the last used
    assert buckets.take("10.0.1.1") and len(buckets) == 256
    assert not buckets.take(PHONE)
    assert buckets.take("192.168.1.61")  # the one dropped: a new bucket
