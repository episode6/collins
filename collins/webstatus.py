# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What `web.status` says of the web interface, in words: the one place its
problems are sentences. `collins-service --check` and `--web-pair` read it; no
window does yet.

GTK-free, and no `gi` at all.
"""

from __future__ import annotations

from collections.abc import Mapping

from .i18n import N_, _

# By `protocol.WEB_PROBLEMS`' names. The first six have nothing listening.
PROBLEMS = {
    "bind": N_("Not listening: the address is none, or not one of a private network"),
    "port": N_("Not listening: the port is not one from 1024 to 65535"),
    # Not looked for again by the minute, so the sentence says what does.
    "openssl": N_(
        "Not listening: openssl, which makes the certificate, is not installed. Once it is, switch the "
        "web interface off and on again"
    ),
    "cert": N_("Not listening: openssl could not make a certificate"),
    "listen": N_("Not listening: the address and port could not be used (tried again every minute)"),
    "sources": N_("Refusing everybody: the allowed sources do not parse"),
    "no-sources": N_("Refusing everybody: no source is allowed yet"),
    "nonlocal-bind": N_(
        "Letting in only addresses listed one by one: this system lets a program use any address"
    ),
}


def problem_text(status: Mapping) -> str:
    """The problem as a sentence, with the system's own words behind it; "" for
    none. A problem a newer service has is shown as it is."""
    problem = str(status.get("problem") or "")
    if not problem:
        return ""
    text = _(PROBLEMS[problem]) if problem in PROBLEMS else problem
    detail = str(status.get("detail") or "")
    return f"{text} ({detail})" if detail else text


def summary(status: Mapping) -> str:
    """One line: off, where it listens, what is wrong."""
    if not status.get("enabled"):
        return _("off")
    problem = problem_text(status)
    if status.get("listening"):
        where = _("listening on {url}").format(url=status.get("url") or "")
        return f"{where}. {problem}" if problem else where
    return problem or _("starting")
