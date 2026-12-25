# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The variables a session and its terminals start with.

Lines a person writes, `NAME=value`, in three lists: the `session_env`
setting (every session), the `reach_session_env` setting (a session able to
route to a client's network) and the session's own (`AppState.session_env`).
They come from a file and over the API, so both halves read them through
here: the service for what it stores and spawns with, the window for what it
says of a list before it is sent.

A value goes in as it is written, with two tokens replaced: `{port}`, a free
loopback port that is the session's own, and `{session}`, its id. Nothing
else is expanded: no shell reads it.

**A value may be a secret.** Nothing here logs or raises with one; a list's
problems are lines handed back to who wrote them, and to nobody else.

GTK-free and standard library only; unit-tested.
"""

from __future__ import annotations

import re
import socket
from collections.abc import Collection

VALUE_MAX = 4096  # characters of one value
NAME_MAX = 256
ENTRIES_MAX = 64  # variables in one list
# What one list holds, comments included. A spawn carries three lists, the
# tokens expanded, to the keeper in one message of a bounded size, and to the
# child in one execve.
LINES_MAX = 256
LIST_BYTES_MAX = 64 * 1024
# Characters of one line, a comment's and the white space before a name
# included: what the API carries (`protocol.ENV_LINE_MAX`, held equal by a
# test), so that a file edited by hand holds no line a reply could not.
LINE_MAX = 8192

PORT_TOKEN = "{port}"
SESSION_TOKEN = "{session}"

# What no line may set: the service's own (`COLLINS_*`), what it strips from
# every shell (`core.SPAWN_ENV_STRIPPED`), and who and where the user is.
PROTECTED_PREFIX = "COLLINS_"
PROTECTED: frozenset[str] = frozenset({
    "NOTIFY_SOCKET",
    "INVOCATION_ID",
    "JOURNAL_STREAM",
    "XDG_RUNTIME_DIR",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
})

_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A tab is the one control character a value may hold.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
_TOKEN_RE = re.compile(re.escape(PORT_TOKEN) + "|" + re.escape(SESSION_TOKEN))
_PORT_TRIES = 32


def is_protected(name: str) -> bool:
    """Whether no line may set *name*."""
    return name in PROTECTED or name.startswith(PROTECTED_PREFIX)


def _parse(line: str) -> tuple[str, str] | None:
    """One line's name and value; None when it is no variable that may be
    set. White space before the name is not part of it."""
    name, equals, value = line.lstrip().partition("=")
    if not equals or len(name) > NAME_MAX or not _NAME_RE.fullmatch(name):
        return None
    if len(value) > VALUE_MAX or is_protected(name):
        return None
    return name, value


def _size(line: str) -> int | None:
    """The line's bytes, None for text that can be no variable's."""
    if _CONTROL_RE.search(line):
        return None
    try:
        return len(line.encode("utf-8"))
    except UnicodeEncodeError:  # a lone surrogate
        return None


def _walk(lines: object) -> tuple[list[tuple[str | None, str, str]], list[str]]:
    """What a list holds, as (name, value, line) with None for a comment's
    name, and the lines dropped. The bounds are on what is kept, so what a
    later line replaces makes room."""
    kept: list[tuple[str | None, str, str]] = []
    bad: list[str] = []
    size = 0
    for line in lines if isinstance(lines, (list, tuple)) else ():
        if not isinstance(line, str) or not line.strip():
            continue
        if len(line) > LINE_MAX:
            bad.append(line)
            continue
        comment = line.lstrip().startswith("#")
        pair = None if comment else _parse(line)
        length = _size(line)
        if length is None or not (comment or pair):
            bad.append(line)
            continue
        name, value = pair or (None, "")
        old = next((entry for entry in kept if name is not None and entry[0] == name), None)
        room = size - (len(old[2].encode("utf-8")) if old else 0)
        names = sum(1 for entry in kept if entry[0] is not None and entry is not old)
        if (
            room + length > LIST_BYTES_MAX
            or len(kept) - bool(old) >= LINES_MAX
            or (name is not None and names >= ENTRIES_MAX)
        ):
            bad.append(line)
            continue
        if old:
            kept.remove(old)
        kept.append((name, value, line))
        size = room + length
    return kept, bad


def parse_lines(lines: object) -> list[tuple[str, str]]:
    """The variables *lines* set, in order, each name once: a later line for
    a name replaces an earlier one. Blank lines and comments (`#`) say
    nothing, and a line that can't be read, names a protected variable or
    passes a bound is dropped (`problems`)."""
    return [(name, value) for name, value, _line in _walk(lines)[0] if name is not None]


def problems(lines: object) -> list[str]:
    """The lines `parse_lines` drops, as they were written."""
    return _walk(lines)[1]


def clean(lines: object) -> tuple[list[str], list[str]]:
    """What is kept of a list a person sends, comments with it, and what is
    dropped."""
    kept, bad = _walk(lines)
    return [line for _name, _value, line in kept], bad


def text_lines(text: str) -> list[str]:
    """The lines of a text box, blank ones left out. A newline alone ends one
    (a pasted CRLF too): a value may hold the other characters that
    `str.splitlines` splits at."""
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    return [line for line in lines if line.strip()]


def expand(value: str, *, port: int, session: str) -> str:
    """*value* with its two tokens replaced; any other `{…}` stays."""
    words = {PORT_TOKEN: str(port), SESSION_TOKEN: session}
    return _TOKEN_RE.sub(lambda found: words[found.group()], value)


def _merged(default_lines: object, reach_lines: object, session_lines: object, ready: bool) -> dict[str, str]:
    merged = dict(parse_lines(default_lines))
    if ready:
        merged.update(parse_lines(reach_lines))
    merged.update(parse_lines(session_lines))
    return merged


def needs_port(default_lines: object, reach_lines: object, session_lines: object, *, ready: bool) -> bool:
    """Whether `build` of the same lists has a port to say."""
    return any(PORT_TOKEN in v for v in _merged(default_lines, reach_lines, session_lines, ready).values())


def build(
    default_lines: object,
    reach_lines: object,
    session_lines: object,
    *,
    ready: bool,
    port: int,
    session: str,
) -> dict[str, str]:
    """The variables of a session: every session's, then with *ready* those of
    one able to route to a client's network, then its own, each later list
    over the one before. A variable that asks for a port when none could be
    had (*port* 0), or for the session's id while nobody knows it, is left
    out: a program would take a port of 0 for one, and `/srv/` for its own."""
    return {
        name: expand(value, port=port, session=session)
        for name, value in _merged(default_lines, reach_lines, session_lines, ready).items()
        if (port or PORT_TOKEN not in value) and (session or SESSION_TOKEN not in value)
    }


def valid_port(port: object) -> bool:
    return isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536


def pick_port(taken: Collection[int] = ()) -> int:
    """A loopback TCP port nothing listens on now, and none of *taken* (other
    sessions'); 0 when there is none to have. It is not reserved."""
    held: list[socket.socket] = []
    try:
        for _try in range(_PORT_TRIES):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            held.append(sock)  # open meanwhile, so the next try gets another
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            if port not in taken:
                return port
    except OSError:
        pass
    finally:
        for sock in held:
            sock.close()
    return 0


# -- one line of text (Preferences) -------------------------------------------------

SEPARATOR = "; "
_SEPARATOR_RE = re.compile(r";(?:\s+|$)")


def split_text(text: str) -> list[str] | None:
    """The list a box of Preferences holds, a `;` and a space between two
    variables (so a value may hold a `;` of its own); None when some of it is
    no variable."""
    lines = [line for line in (part.strip() for part in _SEPARATOR_RE.split(text)) if line]
    kept, bad = clean(lines)
    return None if bad else kept


def join_text(lines: object) -> str:
    return SEPARATOR.join(clean(lines)[0])


def fits_text(lines: object) -> bool:
    """Whether the box can show *lines* and give the same ones back: a value
    with a separator in it reads there as two."""
    return split_text(join_text(lines)) == clean(lines)[0]
