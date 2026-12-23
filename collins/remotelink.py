# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The claude.ai address of a session that is under Remote Control.

The CLI registers a remote-controlled session with claude.ai and writes the
id it got into the transcript (the ``bridge-session`` record,
``remotearchive.bridge_session_id``); claude.ai serves the same session at
``/code/session_<id>`` with the record's ``cse_`` prefix gone. Neither the
record nor the address is documented, so anything unexpected is "no link".

The record says the session was registered, not that it still is: the CLI
keeps the id across a resume and writes nothing when Remote Control is
turned off.

GTK-free, and blocking (the whole transcript is scanned): off the main loop.
"""

from __future__ import annotations

import re
from pathlib import Path

from .remotearchive import bridge_session_id

_BRIDGE_ID = re.compile(r"cse_([A-Za-z0-9_-]{8,64})")


def url_for(bridge_id: str | None) -> str:
    """The session's page for a ``cse_<rest>`` id, or ``""`` for any other."""
    match = _BRIDGE_ID.fullmatch(bridge_id or "")
    return f"https://claude.ai/code/session_{match[1]}" if match else ""


def session_url(jsonl_path: Path | None) -> str:
    """The page of the session *jsonl_path* is the transcript of; ``""``
    when it never was under Remote Control or cannot be read."""
    return url_for(bridge_session_id(jsonl_path)) if jsonl_path is not None else ""
