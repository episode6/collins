"""Whether the service and this window run different Collins builds, GTK-free.

A package upgrade replaces the files but leaves the running service (and
any open window) on the old code, so after one the window and the service
can disagree: each speaks a protocol the other accepts, and the difference
shows only as a feature missing or behaving as last release's did. The
window says so in an orange banner (`MainWindow.sync_version_banner`),
read off the hello's `version` beside this window's `collins.__version__`.

Only a Collins service is compared (`apilink.collins_service_version`):
another server's version numbers its own product, not ours.
"""

from __future__ import annotations

import re

from .i18n import _

SERVICE_OLDER = "service-older"  # a restart of the service picks up the installed build
WINDOW_OLDER = "window-older"  # this window is the stale one: quit and reopen it
DIFFERENT = "different"  # the two differ in a way that orders neither first

_RELEASE_RE = re.compile(r"^v?(\d+(?:\.\d+)*)(.*)$")
_DEV_RE = re.compile(r"^[.\-~+]?dev(\d*)$")


def _key(version: str) -> tuple | None:
    """A sort key for the versions Collins ships: ``X.Y.Z`` and its
    ``X.Y.Z.dev0`` snapshot, which comes before it. None for anything else."""
    match = _RELEASE_RE.match(version.strip())
    if match is None:
        return None
    release = tuple(int(part) for part in match.group(1).split("."))
    while len(release) > 1 and release[-1] == 0:
        release = release[:-1]
    rest = match.group(2)
    if not rest:
        return (release, 1, 0)
    dev = _DEV_RE.match(rest)
    if dev is None:
        return None
    return (release, 0, int(dev.group(1) or 0))


def compare(service: str | None, window: str) -> str | None:
    """None when there is nothing to say (no service version, or the same
    one); else which side is behind, or `DIFFERENT` when that cannot be
    told (a build string neither form above)."""
    if not service or service == window:
        return None
    service_key, window_key = _key(service), _key(window)
    if service_key is None or window_key is None or service_key == window_key:
        return DIFFERENT
    return SERVICE_OLDER if service_key < window_key else WINDOW_OLDER


def banner_words(verdict: str, service: str, window: str) -> str:
    """What the banner says for a `compare` verdict."""
    if verdict == SERVICE_OLDER:
        return _("The service runs Collins {service}, older than this window's {window}. "
                 "Restart it to run the installed version.").format(service=service, window=window)
    if verdict == WINDOW_OLDER:
        return _("This window runs Collins {window}, older than the service's {service}. "
                 "Quit and reopen Collins to update it.").format(service=service, window=window)
    return _("The service runs Collins {service}; this window runs {window}.").format(
        service=service, window=window)
