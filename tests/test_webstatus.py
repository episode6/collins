# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What `web.status` is in words (`collins/webstatus.py`)."""

import pytest

from collins import webstatus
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
    ],
)
def test_one_line(status, line):
    assert webstatus.summary(status) == line
