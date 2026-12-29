# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The service's and the keeper's systemd user units on a box with no GTK.

`collins --install-desktop` writes both units beside the launcher, but it
is the window's (`collins` is an `Adw.Application`), so a pip or pipx
install of the service alone on a headless box had no way to get them.
This is ``collins-service --install-server-units`` and
``--uninstall-server-units``, and ``--check``'s ``units:`` line: the same
templates and ExecStart resolution as `desktopentry` (which imports no gi),
only the units, under ``$XDG_DATA_HOME/systemd/user``. Nothing here
enables or starts a unit.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

from .. import desktopentry

UNIT = desktopentry.UNIT
KEEPER_UNIT = desktopentry.KEEPER_UNIT
UNITS = desktopentry.UNITS

ENABLED_TIMEOUT_S = 5

FIX = "collins-service --install-server-units writes them"


def install_server_units(root: Path | None = None) -> list[Path]:
    """Write both user units under *root* (``$XDG_DATA_HOME`` by default)
    and reload the user manager; return what was written. Strict where
    `desktopentry.install` is lenient: each ExecStart must name an
    installed command (a bare name would be looked up on systemd's own
    PATH, if at all), so ``python3 -m collins.service.main`` out of a
    checkout that was never installed raises FileNotFoundError and writes
    nothing. Run as a console script, the commands are the ones beside it,
    resolved through pipx's ``~/.local/bin`` symlinks to the venv's own."""
    package = desktopentry._PACKAGE
    if missing := [str(package / u) for u in UNITS if not (package / u).is_file()]:
        raise FileNotFoundError("these files are missing from the installed package: " + ", ".join(missing))
    commands = {}
    for unit, command in desktopentry.UNIT_COMMANDS.items():
        if (path := desktopentry.service_launcher_path(command)) is None:
            raise FileNotFoundError(f"no installed {command} to point {unit} at")
        commands[unit] = desktopentry.quote_exec_start(str(path))
    written = desktopentry.write_units(desktopentry.systemd_user_dir(root), commands)
    desktopentry.systemctl_user("daemon-reload")
    return written


def uninstall_server_units(root: Path | None = None) -> list[Path]:
    """Disable and remove the two user units under *root*, whichever of
    `install_server_units` and ``collins --install-desktop`` wrote them;
    return what was removed. Nothing in any other directory is touched (a
    package's under /usr/lib, the user's own under ~/.config). A unit still
    running keeps running until it is stopped."""
    units = desktopentry.systemd_user_dir(root)
    present = [units / u for u in UNITS if (units / u).is_file()]
    if not present:
        return []
    # Before the files go, or `enable`'s symlinks would dangle.
    desktopentry.systemctl_user("disable", "--quiet", *(p.name for p in present))
    for path in present:
        path.unlink()
    desktopentry.systemctl_user("daemon-reload")
    return present


def unit_search_dirs() -> list[Path]:
    """Where the user manager looks for a user unit file, in its order
    (systemd.unit(5)'s directories that a person or a package puts one
    in; the runtime and generator ones are left out)."""
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    # Only when set: the user manager adds no /etc/xdg of its own.
    config_dirs = os.environ.get("XDG_CONFIG_DIRS") or ""
    system = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [
        config / "systemd" / "user",
        *(Path(p) / "systemd" / "user" for p in config_dirs.split(":") if p),
        Path("/etc/systemd/user"),
        desktopentry.systemd_user_dir(),
        *(Path(p) / "systemd" / "user" for p in system.split(":") if p),
        Path("/usr/local/lib/systemd/user"),
        Path("/usr/lib/systemd/user"),
    ]


def find_units(unit: str) -> list[Path]:
    """Every file named *unit* on the search path, the one the user
    manager loads first. A dangling link counts: a mask is a link to
    /dev/null, and it hides what lies below it."""
    return [d / unit for d in unit_search_dirs() if os.path.lexists(d / unit)]


def find_unit(unit: str) -> Path | None:
    """The file the user manager would load *unit* from, or None."""
    found = find_units(unit)
    return found[0] if found else None


def is_masked(path: Path) -> bool:
    try:
        return os.path.realpath(path) == os.devnull
    except OSError:
        return False


def shadowed(unit: str) -> Path | None:
    """The file of *unit* that the user's own copy under
    ``$XDG_DATA_HOME/systemd/user`` is loaded ahead of (a package's, under
    /usr/lib), or None: what `install_server_units` would mask."""
    dirs = unit_search_dirs()
    if (home := desktopentry.systemd_user_dir()) not in dirs:
        return None
    mine = dirs.index(home)
    below = [d / unit for d in dirs[mine + 1 :] if os.path.lexists(d / unit)]
    return below[0] if below else None


def unit_exec_start(path: Path) -> str | None:
    """The program a unit file's ExecStart= runs, unquoted and unescaped;
    None when it has none or cannot be read."""
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return None
    for line in text.splitlines():
        if line.startswith("ExecStart="):
            value = line.removeprefix("ExecStart=").lstrip("-@:+!")
            try:
                words = shlex.split(value)
            except ValueError:
                return None
            return words[0].replace("%%", "%") if words else None
    return None


def is_active(unit: str = UNIT) -> bool | None:
    """Whether systemd runs *unit* now; None when systemctl cannot say (no
    systemctl, or no user manager to ask: an ssh login with no
    ``XDG_RUNTIME_DIR`` exits 1, where an inactive unit is 3 and an
    unknown one 4)."""
    status = desktopentry.systemctl_user("is-active", "--quiet", unit)
    if status == 0:
        return True
    return False if status in (3, 4) else None


def is_enabled(unit: str = UNIT) -> bool | None:
    """Whether systemd starts *unit* by itself; None when systemctl cannot say
    (none, no user manager to ask, no answer in `ENABLED_TIMEOUT_S`). Any state
    it names that is not ``enabled`` is a no: ``enabled-runtime`` too, which is
    over at the next boot. So is a unit it does not know where it names that
    (``not-found``); a systemd that prints nothing on stdout then reads as None."""
    if shutil.which("systemctl") is None:
        return None
    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-enabled", unit],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=ENABLED_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    state = result.stdout.strip()
    if not state:
        return None
    return result.returncode == 0 and state == "enabled"


def verdict() -> str:
    """``--check``'s ``units:`` line: where the user manager would load the
    service's unit from, or why ``systemctl --user`` cannot manage it. A
    note, never a missing requirement: a window spawns the service itself
    where there is no unit."""
    found = {unit: find_unit(unit) for unit in UNITS}
    service = found[UNIT]
    if service is None:
        return (
            "none installed (the service runs without them, but systemctl and journalctl "
            f"cannot manage it; {FIX})"
        )
    for unit, path in found.items():
        if path is None:
            return f"{service}, but no {unit} ({FIX})"
        if is_masked(path):
            return f"{unit} is masked ({path}): systemctl --user unmask {unit}"
        program = unit_exec_start(path)
        if program and not os.path.isabs(program):
            return (
                f"{path} runs a bare {program}, found on systemd's own PATH if at all "
                f"({FIX} with a full path)"
            )
        if program and not os.access(program, os.X_OK):
            return f"{path} runs {program}, which is not installed ({FIX} again)"
    if (below := shadowed(UNIT)) is not None and service.parent == desktopentry.systemd_user_dir():
        return (
            f"{service}, loaded ahead of {below} "
            "(collins-service --uninstall-server-units goes back to it)"
        )
    return str(service)
