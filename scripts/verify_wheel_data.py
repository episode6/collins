#!/usr/bin/env python3
"""CI check: the wheel and sdist really carry the app's runtime data.

`pip install collins` unpacks a wheel and runs nothing else — no post-install
script, no data_files that land anywhere pipx or a venv would look. So every
file the app needs at runtime ships inside the package: the action icons
app.py puts on the icon search path, the app icon, the launcher template
and metainfo `collins --install-desktop` writes out, the translations, the
notification sounds.

They get there through `[tool.setuptools.package-data]` globs over paths that
are *symlinks* into data/, and setuptools has not always followed those — the
failure is silent, and the symptom is a released app whose every toolbar icon
is a missing-image glyph. Hence this check, on the built artifacts rather than
on the source tree. The sdist matters as much as the wheel: `python -m build`
builds the sdist first and the wheel out of it, so anything missing there is
missing from what PyPI serves.

The wheel's console scripts are checked too: `collins`, `collins-service`,
`collins-keeper` and `collins-client`, the commands the systemd user units
and the system packages name. And the conformance kit (conformance/, MIT, spec D12)
is in the sdist and not in the wheel: a server author gets it with the
source, an installed app does not carry it.

Usage: python3 scripts/verify_wheel_data.py [dist-dir]   (default: dist/)
"""

from __future__ import annotations

import configparser
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_ID = "com.episode6.Collins"


def expected() -> set[str]:
    """The in-package paths the app reads at runtime, from the source tree."""
    icons = ROOT / "data" / "icons"
    paths = {
        f"collins/icons/{APP_ID}.svg",
        f"collins/icons/{APP_ID}-panel.svg",
        f"collins/icons/{APP_ID}-panel-working.svg",
        f"collins/icons/{APP_ID}-panel-empty.svg",
        f"collins/{APP_ID}.desktop",
        f"collins/{APP_ID}.metainfo.xml",
        "collins/THIRD_PARTY_LICENSES.md",
        # The systemd user units `collins --install-desktop` writes out: the
        # service's and the keeper's (PR-3.6), which every system package
        # also installs to /usr/lib/systemd/user/.
        "collins/collins-service.service",
        "collins/collins-keeper.service",
    }
    actions = sorted((icons / "hicolor" / "scalable" / "actions").glob("*.svg"))
    if not actions:
        sys.exit(f"error: no action icons under {icons} — is this a full checkout?")
    paths |= {f"collins/icons/hicolor/scalable/actions/{p.name}" for p in actions}
    catalogs = sorted((ROOT / "collins" / "locale").glob("*/LC_MESSAGES/*.mo"))
    paths |= {f"collins/locale/{p.parent.parent.name}/LC_MESSAGES/{p.name}" for p in catalogs}
    # The bundled notification sounds (notifycenter.SOUND_BUNDLED): a
    # "bundled:" choice with no file behind it is silently the beep.
    sounds = sorted((ROOT / "data" / "sounds").glob("*.oga"))
    if not sounds:
        sys.exit(f"error: no sounds under {ROOT / 'data' / 'sounds'} — is this a full checkout?")
    paths |= {f"collins/sounds/{p.name}" for p in sounds}
    return paths


def check(label: str, names: set[str], wanted: set[str]) -> list[str]:
    problems = [f"{label}: missing {name}" for name in sorted(wanted - names)]
    # The Debug artwork is a source-checkout thing (start-debug), left out of
    # the packages for the same reason the .deb leaves it out. Scoped to the
    # icon paths: "Debug" is a plausible thing to find in a module name one
    # day, and a data check has no business failing over that.
    problems += [
        f"{label}: ships the debug-only {n}"
        for n in sorted(names)
        if n.startswith("collins/icons/") and "Debug" in n
    ]
    return problems


# The commands a wheel install puts on PATH, and what each unit's ExecStart
# names: the window, the service and the keeper (PR-3.6); and what a session
# runs a command on its window's machine with. The system packages write or
# install the same four.
SCRIPTS = {
    "collins": "collins.app:main",
    "collins-service": "collins.service.main:main",
    "collins-keeper": "collins.service.keeper:main",
    "collins-client": "collins.reachexec:main",
}


def check_scripts(label: str, archive: zipfile.ZipFile, names: set[str]) -> list[str]:
    """The wheel's console scripts: every command in SCRIPTS, at its entry point."""
    entry_points = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
    if not entry_points:
        return [f"{label}: no entry_points.txt"]
    parser = configparser.ConfigParser()
    parser.read_string(archive.read(entry_points[0]).decode())
    scripts = dict(parser["console_scripts"]) if parser.has_section("console_scripts") else {}
    return [
        f"{label}: console script {name} is {scripts.get(name)!r}, not {target!r}"
        for name, target in SCRIPTS.items()
        if scripts.get(name) != target
    ]


# The conformance kit's pieces the sdist must carry (MANIFEST.in grafts the
# tree), none of which may appear in the wheel.
KIT_IN_SDIST = {
    "conformance/__main__.py",
    "conformance/fake_claude.py",
    "conformance/README.md",
    "conformance/LICENSE",
    "conformance/data/queries.json",
    "conformance/data/decrqm-modes.json",
    "conformance/kit/client.py",
}


def check_kit(label: str, names: set[str], in_sdist: bool) -> list[str]:
    kit = {name for name in names if name.startswith("conformance/")}
    if in_sdist:
        return [f"{label}: missing {name}" for name in sorted(KIT_IN_SDIST - names)]
    return [f"{label}: ships the conformance kit ({sorted(kit)[0]} ...)"] if kit else []


def main(argv: list[str]) -> int:
    dist = Path(argv[1]) if len(argv) > 1 else ROOT / "dist"
    wheels = sorted(dist.glob("*.whl"))
    sdists = sorted(dist.glob("*.tar.gz"))
    if not wheels or not sdists:
        sys.exit(f"error: no wheel and sdist in {dist}; build them first.")

    wanted = expected()
    problems: list[str] = []
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            names = set(archive.namelist())
            problems += check(wheel.name, names, wanted)
            problems += check_scripts(wheel.name, archive, names)
            problems += check_kit(wheel.name, names, in_sdist=False)
    for sdist in sdists:
        with tarfile.open(sdist) as tar:
            # Entries are prefixed with the sdist's own <name>-<version>/ dir.
            names = {name.split("/", 1)[-1] for name in tar.getnames()}
        problems += check(sdist.name, names, wanted)
        problems += check_kit(sdist.name, names, in_sdist=True)

    if problems:
        print("\n".join(problems), file=sys.stderr)
        print(
            f"\n{len(problems)} problem(s). Check [tool.setuptools.package-data] in "
            "pyproject.toml, and that collins/icons is still a symlink to data/icons.",
            file=sys.stderr,
        )
        return 1
    print(f"OK: {len(wanted)} data files in each of {len(wheels)} wheel(s), {len(sdists)} sdist(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
