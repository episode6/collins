# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What `web.status` says of the web interface, in words: the one place its
problems are sentences. Preferences (`websettings`) and `collins-service`'s
`--check`, `--web-pair` and `--web-devices` read it.

GTK-free, and no `gi` at all.
"""

from __future__ import annotations

import time
from collections.abc import Mapping

from . import webauth
from .i18n import N_, _

# How long before the certificate runs out it is said to.
EXPIRY_WARNING_S = 30 * 86400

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
    "cert-address": N_(
        "The certificate is not for the address the machine has now: renew it, and trust it on every phone"
    ),
}

# The two that are the certificate's, with the listener up: a renewal failed.
NOT_RENEWED = {
    "openssl": N_("The certificate could not be renewed: openssl is not installed. The old one stays"),
    "cert": N_("The certificate could not be renewed: openssl could not make one. The old one stays"),
}


def problem_text(status: Mapping) -> str:
    """The problem as a sentence, with the system's own words behind it; "" for
    none. A problem a newer service has is shown as it is."""
    problem = str(status.get("problem") or "")
    if not problem:
        return ""
    said = {**PROBLEMS, **NOT_RENEWED} if status.get("listening") else PROBLEMS
    text = _(said[problem]) if problem in said else problem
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


def when(stamp: object, pattern: str = "%Y-%m-%d %H:%M") -> str:
    """A time of the service's, in this machine's zone; "" for 0 and for what
    is no time at all."""
    if not stamp or not webauth.is_time(stamp):
        return ""
    try:
        return time.strftime(pattern, time.localtime(stamp))
    except (OverflowError, ValueError, OSError):
        return ""


def expiry_text(status: Mapping, now: float) -> str:
    """That the certificate has run out or is about to; "" before that."""
    expires = status.get("cert_expires")
    day = when(expires, "%Y-%m-%d")
    if not day or not status.get("enabled") or expires - now > EXPIRY_WARNING_S:
        return ""
    if expires <= now:
        return _("The certificate ran out on {date}: renew it").format(date=day)
    return _("The certificate runs out on {date}: renew it before then").format(date=day)


def replaced_text(status: Mapping) -> str:
    """That the certificate took another's place, and when; "" when it is the
    first."""
    if "cert_replaced" not in status:
        return ""
    day = when(status["cert_replaced"], "%Y-%m-%d")
    if not day:
        return _("The certificate has changed: every phone has to trust this one")
    return _("The certificate changed on {date}: every phone has to trust this one").format(date=day)


def unsaved_text(status: Mapping) -> str:
    """That a phone is out in the service's memory alone, for now."""
    return _("A revoke is not saved yet") if status.get("devices_unsaved") else ""


def lines(status: Mapping, now: float) -> list[str]:
    """Preferences' status: how it is doing, a revoke that is not saved, then
    the certificate it serves, which is nobody's business while it is switched
    off."""
    said = summary(status)
    out = [said[:1].upper() + said[1:]]
    if unsaved_text(status):
        out.append(unsaved_text(status))
    if status.get("enabled") and status.get("cert_sha256"):
        out.append(_("Certificate (SHA-256): {fingerprint}").format(fingerprint=status["cert_sha256"]))
        soon = expiry_text(status, now)
        if soon:
            out.append(soon)
        elif when(status.get("cert_expires")):
            day = when(status["cert_expires"], "%Y-%m-%d")
            out.append(_("The certificate is good until {date}").format(date=day))
        if replaced_text(status):
            out.append(replaced_text(status))
    return out


def devices(status: Mapping) -> list[dict]:
    """The paired devices, the one seen last first, each name the phone gave
    made fit to show (`webauth.clean_name`)."""
    rows = ({**row, "name": webauth.clean_name(row["name"])} for row in status["devices"])
    return sorted(rows, key=lambda row: (-row["last_seen"], row["id"]))


def device_text(device: Mapping) -> str:
    """A device's line under its name."""
    return _("Last seen {seen} · paired {paired} from {source}").format(
        seen=when(device["last_seen"]) or "?",
        paired=when(device["created"]) or "?",
        source=device["source"],
    )
