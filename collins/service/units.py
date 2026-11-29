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
        commands[unit] = desktopentry._quote_exec(str(path))
    written = desktopentry.write_units(desktopentry.systemd_user_dir(root), commands)
    _systemctl("daemon-reload")
    return written


def uninstall_server_units(root: Path | None = None) -> list[Path]:
    """Disable and remove the two user units under *root* that
    `install_server_units` (or ``collins --install-desktop``) wrote; return
    what was removed. A package's units under /usr/lib are never touched.
    A unit still running keeps running until it is stopped."""
    units = desktopentry.systemd_user_dir(root)
    present = [units / u for u in UNITS if (units / u).is_file()]
    if not present:
        return []
    # Before the files go, or `enable`'s symlinks would dangle.
    _systemctl("disable", "--quiet", *(p.name for p in present))
    for path in present:
        path.unlink()
    _systemctl("daemon-reload")
    return present


def unit_search_dirs() -> list[Path]:
    """Where the user manager looks for a user unit file, in its order
    (systemd.unit(5)'s directories that a person or a package puts one
    in; the runtime and generator ones are left out)."""
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    system = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [
        config / "systemd" / "user",
        Path("/etc/systemd/user"),
        desktopentry.systemd_user_dir(),
        *(Path(p) / "systemd" / "user" for p in system.split(":") if p),
        Path("/usr/local/lib/systemd/user"),
        Path("/usr/lib/systemd/user"),
    ]


def find_unit(unit: str) -> Path | None:
    """The file the user manager would load *unit* from, or None."""
    for directory in unit_search_dirs():
        if (path := directory / unit).is_file():
            return path
    return None


def unit_exec_start(path: Path) -> str | None:
    """The program a unit file's ExecStart= runs, unquoted; None when it
    has none or cannot be read."""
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
            return words[0] if words else None
    return None


def verdict() -> str:
    """``--check``'s ``units:`` line: where the user manager would load the
    service's unit from, or why ``systemctl --user`` cannot manage it. A
    note, never a missing requirement: a window spawns the service itself
    where there is no unit."""
    fix = "collins-service --install-server-units writes them"
    found = {unit: find_unit(unit) for unit in UNITS}
    service = found[UNIT]
    if service is None:
        return (
            "none installed (the service runs without them, but systemctl and journalctl "
            f"cannot manage it; {fix})"
        )
    for unit, path in found.items():
        if path is None:
            return f"{service}, but no {unit} ({fix})"
        program = unit_exec_start(path)
        if program and os.path.isabs(program) and not os.access(program, os.X_OK):
            return f"{path} runs {program}, which is not installed ({fix} again)"
    return str(service)


def _systemctl(*args: str) -> None:
    """``systemctl --user ARGS``, best effort: no systemd, no session, or a
    failure leaves things as they are (the next login reads the files)."""
    if shutil.which("systemctl") is None:
        return
    try:
        subprocess.run(
            ["systemctl", "--user", *args],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
