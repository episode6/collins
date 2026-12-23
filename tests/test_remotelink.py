# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The claude.ai address of a remote-controlled session."""

import json

import pytest

from collins import remotelink


def test_the_address_is_the_id_with_its_prefix_swapped():
    assert (
        remotelink.url_for("cse_01ATZ91pwHT23xH36gMLf9gG")
        == "https://claude.ai/code/session_01ATZ91pwHT23xH36gMLf9gG"
    )


@pytest.mark.parametrize(
    "bridge_id",
    [None, "", "cse_", "cse_short", "session_01ATZ91pwHT23", "cse_01ATZ91p/../x", "cse_01ATZ91pwHT\n",
     "cse_" + "a" * 65],
)
def test_anything_else_is_no_link(bridge_id):
    assert remotelink.url_for(bridge_id) == ""


def test_a_transcripts_link(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text('{"type": "user"}\n')
    assert remotelink.session_url(path) == ""
    with path.open("a") as handle:
        handle.write(json.dumps({"type": "bridge-session", "bridgeSessionId": "cse_0123456789"}) + "\n")
    assert remotelink.session_url(path) == "https://claude.ai/code/session_0123456789"
    assert remotelink.session_url(tmp_path / "gone.jsonl") == ""
    assert remotelink.session_url(None) == ""
