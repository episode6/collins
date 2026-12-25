# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What `web.status` is in words (`collins/webstatus.py`)."""

import time

import pytest

from collins import webauth, webstatus
from collins.api import protocol


def test_every_problem_has_its_sentence():
    assert set(webstatus.PROBLEMS) == protocol.WEB_PROBLEMS


@pytest.mark.parametrize(
    "status, line",
    [
        ({"enabled": False, "problem": ""}, "off"),
        ({"enabled": True, "listening": False, "problem": ""}, "starting"),
        (
            {"enabled": True, "listening": True, "url": "https://10.0.0.5:7443/", "problem": ""},
            "listening on https://10.0.0.5:7443/",
        ),
        (
            {"enabled": True, "listening": True, "url": "https://10.0.0.5:7443/", "problem": "no-sources"},
            "listening on https://10.0.0.5:7443/. Refusing everybody: no source is allowed yet",
        ),
        (
            {"enabled": True, "listening": False, "problem": "openssl", "detail": "not found"},
            "Not listening: openssl, which makes the certificate, is not installed. Once it is, "
            "switch the web interface off and on again (not found)",
        ),
        ({"enabled": True, "listening": False, "problem": "tomorrow"}, "tomorrow"),
        (
            {"enabled": True, "listening": True, "url": "https://10.0.0.5:7443/", "problem": "openssl"},
            "listening on https://10.0.0.5:7443/. The certificate could not be renewed: openssl is not "
            "installed. The old one stays",
        ),
    ],
)
def test_one_line(status, line):
    assert webstatus.summary(status) == line


NOW = 1_800_000_000
DAY = 86400
SHA = ":".join(["AB"] * 32)


def on(**kw):
    return {
        "enabled": True, "listening": True, "url": "https://10.0.0.5:7443/", "problem": "", "detail": "",
        "cert_sha256": SHA, "cert_expires": NOW + 3000 * DAY, "devices": [], **kw,
    }  # fmt: skip


def day(stamp):
    return time.strftime("%Y-%m-%d", time.localtime(stamp))


def test_the_lines_of_preferences():
    assert webstatus.lines(on(), NOW) == [
        "Listening on https://10.0.0.5:7443/",
        f"Certificate (SHA-256): {SHA}",
        f"The certificate is good until {day(NOW + 3000 * DAY)}",
    ]
    off = on(enabled=False, listening=False, cert_expires=NOW)
    assert webstatus.lines(off, NOW) == ["Off"] and webstatus.expiry_text(off, NOW) == ""
    # A revoke that is not on disk is said whatever else is, off or not.
    assert webstatus.lines({**off, "devices_unsaved": True}, NOW) == ["Off", "A revoke is not saved yet"]
    assert webstatus.lines(on(devices_unsaved=False), NOW) == webstatus.lines(on(), NOW)
    changed = webstatus.lines(on(cert_replaced=NOW - DAY), NOW)[-1]
    assert changed == f"The certificate changed on {day(NOW - DAY)}: every phone has to trust this one"
    changed = webstatus.lines(on(cert_replaced=0), NOW)[-1]
    assert changed == "The certificate has changed: every phone has to trust this one"


@pytest.mark.parametrize("left, said", [
    (31 * DAY, ""),
    (30 * DAY, "The certificate runs out on {}: renew it before then"),
    (1, "The certificate runs out on {}: renew it before then"),
    (0, "The certificate ran out on {}: renew it"),
    (-DAY, "The certificate ran out on {}: renew it"),
])  # fmt: skip
def test_a_certificate_that_runs_out(left, said):
    status = on(cert_expires=NOW + left)
    said = said.format(day(NOW + left))
    assert webstatus.expiry_text(status, NOW) == said
    assert (said in webstatus.lines(status, NOW)) is bool(said)


@pytest.mark.parametrize("stamp", [0, None, 1e300, -1e300, float("nan"), "x", True])
def test_what_is_no_time_is_not_shown(stamp):
    assert webstatus.when(stamp) == ""
    assert len(webstatus.lines(on(cert_expires=stamp), NOW)) == 2


def test_the_devices_the_last_seen_first():
    def row(device, seen, name="Phone"):
        return {"id": device, "name": name, "created": NOW, "last_seen": seen, "source": "10.0.0.9"}

    rows = [row("a", 1), row("b", 3, "<b>\u202ex\n" + "y" * 200), row("d", 2), row("c", 2)]
    shown = webstatus.devices(on(devices=rows))
    assert [device["id"] for device in shown] == ["b", "c", "d", "a"]
    assert shown[0]["name"].startswith("<b>xy") and len(shown[0]["name"]) == webauth.DEVICE_NAME_MAX
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(NOW))
    assert webstatus.device_text(row("a", 0)) == f"Last seen ? · paired {stamp} from 10.0.0.9"
