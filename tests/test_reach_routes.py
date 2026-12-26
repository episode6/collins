# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`reachroutes`: which networks this device lends a session (client-reach
spec §3.4.1). The detection reads canned `ip -json` output; nothing here runs
`ip` or depends on the machine it runs on."""

import json
import subprocess

import pytest

from collins import reachroutes
from collins.api import protocol
from collins.service.reach import clean_routes


def link(name, kind=None, link_type="ether", flags=("BROADCAST", "MULTICAST", "UP", "LOWER_UP")):
    made = {"ifindex": 2, "ifname": name, "flags": list(flags), "link_type": link_type}
    return {**made, "linkinfo": {"info_kind": kind}} if kind else made


def route(dst, dev, **more):
    return {"dst": dst, "dev": dev, "protocol": "kernel", "scope": "link", "flags": [], **more}


LO = link("lo", link_type="loopback", flags=("LOOPBACK", "UP", "LOWER_UP"))
WIFI = link("wlan0")
WIFI_NET = route("192.168.1.0/24", "wlan0", prefsrc="192.168.1.20")
DEFAULT = route("default", "wlan0", gateway="192.168.1.1")


class Ip:
    """`subprocess.run` for the two commands `detect_routes` runs."""

    def __init__(self, links, routes):
        self.answers = {"link": links, "route": routes}
        self.ran = []

    def __call__(self, argv, **kwargs):
        assert argv[0] == "ip" and "-json" in argv and kwargs["timeout"] == 1.0
        assert kwargs["check"] and kwargs["stdin"] == subprocess.DEVNULL
        self.ran.append(argv)
        answer = self.answers["link" if "link" in argv else "route"]
        if isinstance(answer, Exception):
            raise answer
        out = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return subprocess.CompletedProcess(argv, 0, out, b"")


def detect(links, routes):
    return reachroutes.detect_routes(run=Ip([LO, *links], routes))


# ---- what an offer may name ----------------------------------------------------


GARBAGE = [
    "10.0.0.0/8", "10.0.0.1/8", "10.0.0.0", "010.0.0.0/8", "10.0.0.0/08", "10.0.0.0/255.0.0.0", "10.0/8",
    "0.0.0.0/0", "0.0.0.0/8", "127.0.0.0/8", "127.0.0.1/32", "126.0.0.0/7", "224.0.0.0/4", "240.0.0.0/4",
    "255.255.255.255/32", "128.0.0.0/1", "8.8.8.8/32", "192.168.1.0/24", "192.168.1.0/24", "192.168.1.7/32",
    "fd00::/8", "::/0", "", " 10.1.0.0/16", "10.1.0.0/16\n", "10.0.0.0/33", "300.0.0.0/8", "router.lan",
    None, 3, b"10.0.0.0/8", ["10.0.0.0/8"], {}, "10.٠.0.0/16",
]  # fmt: skip


def test_only_networks_an_offer_may_name_are_read():
    assert [str(net) for net in reachroutes.parse_routes(GARBAGE)] == [
        "10.0.0.0/8", "8.8.8.8/32", "192.168.1.0/24", "192.168.1.7/32",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "values", [GARBAGE, [], None, "10.0.0.0/8", 7, [f"10.{n}.0.0/16" for n in range(99)]]
)
def test_it_is_the_rule_the_service_applies(values):
    """What this device goes by at a dial is what the service heard."""
    ours = reachroutes.parse_routes(values)
    theirs = clean_routes(values) if isinstance(values, list) else []
    assert [str(net) for net in ours] == [str(net) for net in theirs]
    assert len(ours) <= protocol.REACH_ROUTES_MAX


@pytest.mark.parametrize(
    "text,routes",
    [
        ("", []),
        (" , ", []),
        ("192.168.1.0/24", ["192.168.1.0/24"]),
        (" 192.168.1.0/24 ,10.0.0.0/8,, 192.168.1.0/24", ["192.168.1.0/24", "10.0.0.0/8"]),
        ("192.168.1.0/24, 10.0.0.1/8", None),
        ("192.168.1.0/24 10.0.0.0/8", None),
        ("127.0.0.0/8", None),
        (", ".join(f"10.{n}.0.0/16" for n in range(protocol.REACH_ROUTES_MAX + 1)), None),
    ],
)
def test_the_box_in_preferences_takes_a_whole_list_or_none(text, routes):
    assert reachroutes.split_routes(text) == routes
    if routes is not None:
        assert reachroutes.split_routes(reachroutes.join_routes(routes)) == routes


def test_a_stored_value_of_another_shape_shows_as_what_text_it_has():
    assert reachroutes.join_routes(["10.0.0.0/8", 3, None]) == "10.0.0.0/8"
    assert reachroutes.join_routes("10.0.0.0/8") == reachroutes.join_routes(None) == ""


# ---- the person's list, or the detection -----------------------------------------


def test_the_persons_list_wins_and_an_unusable_one_offers_nothing(monkeypatch):
    found = ["192.168.1.0/24"]
    assert reachroutes.effective_routes([], found) == found
    assert reachroutes.effective_routes(None, found) == found
    assert reachroutes.effective_routes(["10.8.0.0/16", "x"], found) == ["10.8.0.0/16"]
    assert reachroutes.effective_routes(["x"], found) == []
    asked = []
    monkeypatch.setattr(reachroutes, "detect_routes", lambda: asked.append(1) or found)
    assert reachroutes.current_routes(["10.8.0.0/16"]) == ["10.8.0.0/16"]
    assert reachroutes.current_routes(["x"]) == [] and asked == []
    assert reachroutes.current_routes([]) == found and asked == [1]
    monkeypatch.setattr(reachroutes, "detect_routes", lambda: asked.append(2))  # it could not tell
    assert reachroutes.current_routes([]) is None and asked == [1, 2]
    assert reachroutes.current_routes(["10.8.0.0/16"]) == ["10.8.0.0/16"]
    assert reachroutes.current_routes(["x"]) == [] and asked == [1, 2]


# ---- the detection -----------------------------------------------------------------


def test_the_network_of_the_wifi_is_found():
    assert detect([WIFI], [DEFAULT, WIFI_NET]) == ["192.168.1.0/24"]


@pytest.mark.parametrize(
    "links,dropped",
    [
        ([link("wg0", "wireguard", link_type="none")], route("10.8.0.0/24", "wg0")),
        ([link("docker0", "bridge")], route("172.17.0.0/16", "docker0")),
        ([link("virbr0", "bridge")], route("192.168.122.0/24", "virbr0")),
        ([link("tun0", "tun", link_type="none")], route("10.9.0.0/24", "tun0")),
        ([link("tap0", "tun")], route("10.9.0.0/24", "tap0")),
        ([link("ppp0", link_type="ppp")], route("10.9.0.0/24", "ppp0")),
        ([link("vpn0", link_type="none")], route("10.9.0.0/24", "vpn0")),  # says no kind of itself
        ([], route("10.0.0.0/8", "wlan0", gateway="192.168.1.254")),
        ([], route("10.0.0.0/8", "wlan0", via={"family": "inet6", "host": "fe80::1"})),
        ([link("eth0", flags=("BROADCAST", "MULTICAST"))], route("10.1.0.0/16", "eth0")),
        ([link("eth0", flags=("NO-CARRIER", "BROADCAST", "UP"))], route("10.1.0.0/16", "eth0")),
        ([], route("10.1.0.0/16", "gone0")),
        ([], {"dst": "10.1.0.0/16", "nexthops": [{"dev": "wlan0"}]}),
        ([], route("203.0.113.0/24", "wlan0")),
        ([], route("169.254.0.0/16", "wlan0")),
        ([], route("172.16.0.0/11", "wlan0")),
        ([], route("10.1.2.3", "wlan0")),
        ([], route("127.0.0.0/8", "lo")),
        ([], {"dev": "wlan0"}),
        ([], {"dst": 5, "dev": "wlan0"}),
    ],
)
def test_what_is_not_this_devices_own_network_is_dropped(links, dropped):
    assert detect([WIFI, *links], [DEFAULT, dropped, WIFI_NET]) == ["192.168.1.0/24"]


@pytest.mark.parametrize("net", ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"])
def test_each_private_range_is_found(net):
    assert detect([WIFI], [route(net, "wlan0")]) == [net]


def test_a_network_inside_another_and_one_listed_twice_go():
    routes = [
        route("10.1.0.0/16", "wlan0"),
        route("10.0.0.0/8", "wlan0"),
        route("192.168.1.0/24", "wlan0", metric=100),
        route("192.168.1.0/24", "eth0", metric=600),
    ]
    assert detect([WIFI, link("eth0")], routes) == ["10.0.0.0/8", "192.168.1.0/24"]


def test_a_dropped_route_hides_nothing():
    """The wide one is a router's, so the narrow one is not inside a found one."""
    routes = [route("192.168.0.0/16", "wlan0", gateway="192.168.1.1"), WIFI_NET]
    assert detect([WIFI], routes) == ["192.168.1.0/24"]


def test_with_only_a_default_route_there_is_nothing():
    assert detect([WIFI], [DEFAULT]) == [] == detect([WIFI], [])


@pytest.mark.parametrize(
    "bad",
    [
        FileNotFoundError("ip"),
        subprocess.TimeoutExpired("ip", 1),
        subprocess.CalledProcessError(1, "ip"),
        b"not json",
        b"\xff",
        b"",
        {"dst": "10.0.0.0/8"},
        {},
        "",
        3,
        None,
        [WIFI, WIFI_NET, "10.1.0.0/16"],
        [{"ifname": ["wlan0"], "flags": 5, "link_type": "ether", "linkinfo": 7, "dev": ["wlan0"]}],
    ],
)
@pytest.mark.parametrize("which", ["link", "route"])
def test_networks_that_could_not_be_read_are_not_none(which, bad):
    """Whichever of the two runs it was, and with no exception."""
    ip = Ip(bad if which == "link" else [LO, WIFI], bad if which == "route" else [WIFI_NET])
    assert reachroutes.detect_routes(run=ip) is None
    assert ip.ran[0] == ["ip", "-json", "-details", "link", "show"]


def test_two_good_runs_with_nothing_in_them_are_no_network():
    assert reachroutes.detect_routes(run=Ip([], [])) == []
    assert reachroutes.detect_routes(run=Ip([LO], [WIFI_NET])) == []  # the Wi-Fi is off
