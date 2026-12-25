---
name: collins-packaging-and-ci
description: >-
  How Collins is packaged, versioned and built in CI: the wheel and its
  package-data symlinks into data/, collins --install-desktop, the .deb
  (scripts/build_deb.sh, debian/), the Fedora spec and COPR (packaging/fedora),
  the Ubuntu PPA source builds (packaging/build-ppa-source.sh), the AUR recipe,
  the prebuilt CI images (.github/docker/ci.Dockerfile, ci-image.yml), the
  ci.yml jobs, verify_versions.py / verify_wheel_data.py, the version scheme
  and the four changelogs, release.yml, and how every channel splits the
  one wheel into a collins-service package (the service, the keeper and
  their never-enabled systemd user units, KillMode=process, libsoup 3) and
  the collins window package. Use when adding a data file,
  icon, sound or dependency, changing a workflow or Dockerfile, touching
  version numbers or changelogs, or debugging a packaging/CI job. For cutting
  or shipping a release use release-branch-skill / ship-release-skill.
---

# Packaging and CI

Authoritative long-form docs: `packaging/README.md` (channels, PPA and COPR
mechanics, the CI image), `RELEASE_CHECKLIST.md` (versions, changelogs, the
release flow). This skill is the working summary plus the traps.

## What ships and from where

| Channel | Source of truth | Notes |
| --- | --- | --- |
| PyPI (`pipx install --system-site-packages collins`) | `pyproject.toml`, `release.yml` `pypi` job (trusted publishing, `pypi` environment for the OIDC claim) | `dependencies = []` on purpose — GTK comes from the distro |
| `.deb` on GitHub releases | `scripts/build_deb.sh` | adds no apt source |
| `.rpm` on GitHub releases | `packaging/fedora/build-copr-srpm.sh --rebuild` | noarch, dist tag empty |
| Ubuntu PPA `ppa:episode6/stable` (noble, resolute) | `debian/` (native format, `dh` + `pybuild`), `packaging/build-ppa-source.sh` | channel archive shared by all episode6 apps: **leaf apps only, never a rebuilt system library** |
| Fedora COPR `episode6/stable` (Fedoras, rawhide, epel-10) | `packaging/fedora/collins.spec` | COPR signs; `COPR_API_CONFIG` token expires every 180 days |
| AUR | `packaging/aur/PKGBUILD` + `.SRCINFO` | not yet automated on main |

Jammy/bookworm are out permanently (libadwaita 1.1/1.2 vs the 1.5 floor);
Debian can't be reached from a PPA. Flatpak is specced, not started (needs a
host agent because of the pid namespace).

**The wheel is the whole of a pip install** — no post-install hook — so
everything the app reads at runtime is package data declared in
`pyproject.toml`: locale `.mo`s, `THIRD_PARTY_LICENSES.md`, the app and
panel SVGs, `icons/hicolor/scalable/actions/*.svg`, `sounds/*.oga`, the
desktop file and metainfo. The in-tree paths are **symlinks into `data/`** (`collins/icons`,
`collins/sounds`, `collins/com.episode6.Collins.desktop`, `…metainfo.xml`;
`THIRD_PARTY_LICENSES.md` runs the other way, real file in the package). The
Debug icon variants are listed out of the globs (a checkout-only thing).
setuptools has not always globbed through symlinked directories and fails
silently, hence `scripts/verify_wheel_data.py` in the `packaging` job.
`collins --install-desktop` (`desktopentry.py`, no gi) writes launcher, icon
and metainfo under `XDG_DATA_HOME`; `Exec=` is the resolved script path,
quoted per the Desktop Entry Spec (`desktop-file-validate` errors on an
unquoted one). It is reached only through `collins`, an `Adw.Application`,
so the GTK-free way to the two systemd user units is the service's own
`collins-service --install-server-units` / `--uninstall-server-units`
(`collins/service/units.py`): only the units, each `ExecStart` the console
script beside the one running (`desktopentry._running_bin_dir`, resolved
through pipx's `~/.local/bin` symlinks into the venv), refusing rather than
writing a bare name. A unit's `ExecStart` is quoted by
`desktopentry.quote_exec_start` (systemd's `%%` escape, then double
quotes), never by `_quote_exec`, which is Desktop Entry quoting and leaves
`%` for systemd to expand. No `$$`: systemd substitutes variables in the
arguments only, and a `$$` in the program is looked for as written
(`systemd-analyze --user verify` says so). `--check`'s `units:` line reads the
same unit search path (a mask, a bare or vanished `ExecStart`, a user copy
shadowing a package's), and the install warns of a service already running
outside systemd: it holds `service.lock`, so the unit's start exits 0 at once. `desktopentry` is a client module, so a new disk site in it is filed
in `tests/pathless_allowlist.py`'s `DEVICE`; the service-only lookups live
in `service/units.py`, which the pathless walker does not read. Adding an
asset means: the file under `data/`, a
package-data glob (or an explicit entry), `verify_wheel_data.py`,
`data/install.sh`, `scripts/build_deb.sh`, `debian/rules`, the spec's
`%files` if not covered — action icons are globbed everywhere already;
sounds also need license notices in `THIRD_PARTY_LICENSES.md`,
`debian/copyright`, the spec `License:` and the PKGBUILD `license` array.

## The service: `collins-service`, `collins-keeper` and their units

Collins is two programs (split-service spec §3.10) plus the pty keeper
(PR-3.6) and `collins-client`, the program a session's shell runs to have a
command run on the client, and every channel ships all four commands. The
entry points are `[project.scripts]` in `pyproject.toml` (`collins-service =
"collins.service.main:main"`, `collins-keeper =
"collins.service.keeper:main"`, `collins-client =
"collins.reachexec:main"`; a session's own `PATH` has the copy the service
writes, never this one), so a wheel install has them beside
`collins`, and `verify_wheel_data.py` checks the wheel's console scripts.
The systemd user units `data/collins-service.service` and
`data/collins-keeper.service` are package data through the
`collins/collins-service.service` and `collins/collins-keeper.service`
symlinks (listed in `pyproject.toml`'s package-data and in
`verify_wheel_data.py`'s expected set) because `collins --install-desktop`
(`desktopentry.py`) writes both to `$XDG_DATA_HOME/systemd/user/` with
`ExecStart=` resolved to the installed scripts and runs `systemctl --user
daemon-reload`, for a pip install. Each recipe installs both units itself,
**never enabled and never started by the package** — the window starts the
service on demand, the service the keeper, and the user enables the
service for login (`service.md`).

**A module run by its path**: `collins/reachguard.py`, which the *window*
starts as `[sys.executable, "-I", reachguard.__file__]` (client reach's
guard). It is package code like any other, so no recipe, `package-data` or
`verify_wheel_data.py` line names it; it has no console script, and rides
the one Python tree in `collins-service`, where `verify_package_split.py`'s
`SERVICE_NEEDS` looks for it. The interpreter is the window's own (a pipx
venv's too), and `-I` keeps the user's `PYTHONPATH` and site off it, so it
imports the standard library alone.

**Two packages from one wheel** (spec §3.24, PR-3.7). The wheel stays one;
every system channel cuts it into `collins-service` (the whole Python
package — one tree, the window's modules ride along unimported — both
service commands, both units; depends on PyGObject, GLib's typelibs and
libsoup 3 only, recommends `bubblewrap`, `bindfs`, `fuse3`, `openssl`, `passt`, `nftables`;
installable alone on a headless box) and `collins` (the launcher, desktop entry, icons,
metainfo; the GTK stack and the markdown parser; depends on the
`collins-service` of the same build, since the window's code is in it).
`scripts/verify_package_split.py deb|rpm <service> <app>` holds a pair to
that: every file in exactly one, each package's must-haves, nothing of the
other half.

| Channel | The split | The commands | The units |
| --- | --- | --- | --- |
| `.deb` (`scripts/build_deb.sh`) | two staging roots, two control blocks (Depends equal to `debian/control`'s) | hand-written `usr/bin/collins-service`, `collins-keeper` and `collins-client` (`from collins.service.main import main`, like the `collins` launcher) | `cp` to `usr/lib/systemd/user/` |
| PPA (`debian/`) | two stanzas in `control`; pybuild stages into `debian/python3-collins` (`PYBUILD_NAME`; noble's pyproject plugin ignores `PYBUILD_DESTDIR`, so don't reach for it), `dh_install` / `dh_missing --fail-missing` run with `--sourcedir=debian/python3-collins`, and `debian/collins-service.install` / `collins.install` divide it (`debian/clean` removes the staging tree); `collins-service (= ${source:Version})`; `collins-service` has `Breaks`/`Replaces: collins (<< 0.1.5~)`, the transition from a pre-split `collins` that owned the Python tree (also in `build_deb.sh`; a fixed marker, never bumped; `verify_package_split.py` checks it; rpm and pacman need nothing) | pybuild's console scripts | `install -Dm644` into `debian/collins-service/usr/lib/systemd/user/`; `dh_installsystemduser --no-enable` and `dh_installsystemd --no-enable --no-start` overridden so the maintainer scripts neither enable nor (re)start them |
| RPM (`collins.spec`) | `%package service`; `%files service -f %{pyproject_files}`; `Requires: collins-service = %{version}-%{release}`; the service needs `python3-gobject-base` (no cairo), the window `python3-gobject` | `%{_bindir}/collins-service`, `collins-keeper`, `collins-client` in `%files service` | `%{_userunitdir}` (`BuildRequires: systemd-rpm-macros`), in `%files service` |
| AUR (`PKGBUILD`) | `pkgname=('collins' 'collins-service')`; `build()` stages one `python -m installer` run, each `package_*()` takes its half; `.SRCINFO`'s `depends = collins-service=<pkgver>-<pkgrel>` is checked by `verify_versions.py` | python-installer's console scripts | `install -Dm644` to `/usr/lib/systemd/user/` |
| pip / pipx | one wheel | the console scripts | `collins --install-desktop` (with the launcher), or `collins-service --install-server-units` (only the units, no GTK: `service/units.py`, sharing `desktopentry.write_units` and the ExecStart resolution) |
| checkout (`data/install.sh`) | — | none: `connection.service_argv` falls back to `python3 -m collins.service.main`, the service to `python3 -m collins.service.keeper`; with an installed `collins-service` on `PATH` the window spawns that one, which runs the checkout only under `start-debug`'s `PYTHONPATH` (so both debug launchers exec `start-debug`) | none |
| checkout, as a user install (`scripts/install-service.sh`) | one wheel | pipx's console scripts | written under `$XDG_DATA_HOME/systemd/user/` by the venv's own `collins-service --install-server-units` |

`scripts/install-service.sh` stops every running `collins-service` of the user before it installs and again after (a connected window may have restarted the old one meanwhile). It signals only what `SERVICE_RE` matches, a command line that is the service itself, and `tests/test_install_service_script.py` pins that pattern: a loose one would signal a shell, a `journalctl` or an agent that merely mentions the name. **It stops debug and e2e services too, so never run it on a machine to test it**: run it in a container (pipe the tree in, since a bind mount of the repo trips the worktree guard).

CI: the `packaging` job runs `verify_package_split.py` on `build_deb.sh`'s
two debs, extracts both, imports `collins.app` and the service from them,
and asserts both commands and both units; each `ppa-source` leg builds the
binary packages from the source package it made (`dpkg-source -x` +
`dpkg-buildpackage -b`, what Launchpad does next; a source upload alone
never runs `debian/rules binary`) and runs the split check on them; the
`rpm` job runs the split check on the two RPMs, `dnf install`s both, and
asserts the four paths and who owns them. A renamed entry point, a unit
that fell out of a recipe or a file in the wrong package fails there.

**libsoup 3** is a hard dependency since the split (the WebSocket between
the window and the service: `collins/api/client.py`, `service/main.py`;
without the typelib the window cannot start its service): `gir1.2-soup-3.0`
in both stanzas of `debian/control` and of `build_deb.sh`'s controls
(with `gir1.2-glib-2.0`, the Depends lists kept equal), `Requires:
libsoup3` in both of the spec's packages, `libsoup3` in both of the
PKGBUILD's packages *and* `.SRCINFO` (the AUR indexes `.SRCINFO`;
regenerate it with `makepkg --printsrcinfo` on every PKGBUILD edit, not
only at a version bump), `gir1.2-soup-3.0` in the CI Dockerfile for the
e2e stack, and the install lines in `docs/guide/getting-started.md`.

**`KillMode=process`** (spec D52) is what makes an upgrade safe: systemd
signals the service alone on a stop or restart, never the ptys' children
or the CLI's `/bg` daemon; with the keeper (PR-3.6) the sessions run on
and the next service adopts them, and without one the service's own stop
sequence ends the foreground sessions gracefully (resumable); the daemon
and its agents run on either way. **The keeper's unit**
(`data/collins-keeper.service`, `collins/collins-keeper.service` by
symlink, `KillMode=process` too, `Type=simple`, the `collins-keeper`
script in `[project.scripts]`) ships in the wheel's package data and is
written beside the service's by `collins --install-desktop`
(`desktopentry.KEEPER_UNIT`), and every system channel installs it beside
the service's in the `collins-service` package (PR-3.7);
`scripts/verify_wheel_data.py`'s `expected()` holds it. A package upgrade restarts nothing anyway (the `--no-enable`
overrides, and no `%systemd_user_post` / `%systemd_user_postun` scriptlets
in the spec), so the old service keeps serving the new window through the
protocol window until *Restart service*; changing the unit's `ExecStart`
or `KillMode` reaches a running install only at that restart (and the
`--install-desktop` or `--install-server-units` copy only when it is run again). Keep
`data/collins-service.service`, the `desktopentry.write_units` writer and the
spec's `%changelog` / `debian/changelog` wording ("never enabled, never
restarted by the package") in step.

## Versions and changelogs

`pyproject.toml`'s `version` is the reference; `collins/__init__.py`, the top
`debian/changelog` entry (always targeted at `UNRELEASED` in git — the
per-series `0.1.2~noble1` is stamped in a temp tree) and the spec's
`Version:` must match exactly; `docs/releases.md` needs a `### v<VERSION>`
section and the spec a `%changelog` entry. The metainfo's top `<release>` and
the AUR `pkgver` track *shipped* versions and may lag but never lead.
`scripts/verify_versions.py` enforces all of it (CI `verify-versions`;
`ship-release.py` re-checks). `main` always carries the **next** version
(plain `MAJOR.MINOR.PATCH`, no snapshot markers); cutting bumps the patch,
hotfixes append a fourth segment (`0.1.1.1`). **Four changelogs** must
describe every release: `docs/releases.md` (verbatim release notes),
`debian/changelog` (one `*` bullet per headline, packaging first), the
metainfo `<release><description>`, and the spec `%changelog`. Keep the
UNRELEASED entries current as PRs merge. Launchpad **burns version strings
forever** (rejected uploads included); COPR does not.

## CI

**The conformance kit ships in the sdist, not the wheel.** `conformance/`
(MIT, server-side spec D12) is a product for a server author, not something
the app imports: `MANIFEST.in` grafts it into the sdist, `packages.find`
(`collins*`) keeps it out of the wheel, and `scripts/verify_wheel_data.py`
asserts both (its `__main__.py`, `fake_claude.py`, `README.md`, `LICENSE` and
`data/queries.json` in the sdist; no `conformance/` name in the wheel). The
`.deb`, RPM and AUR packages install the wheel's tree and so carry none of
it; the PPA and COPR source packages take the whole tree and so do, under
the `conformance/*` stanza of `debian/copyright`.

`.github/workflows/ci.yml` on pushes to `main`/`release/**` and PRs: `image`
(reusable `ci-image.yml`: builds/pushes the three GHCR tags only when the
Dockerfile hash has no tag yet), `lint` (bare runner, `ruff==0.16.4` pinned),
`test` (unit suite in the full image; `tests/conftest.py` keeps it GTK-free
even though the image has GTK), `e2e-shard (1..5)` (`xvfb-run …
scripts/run_e2e.py --timeout 120 --shard N/5`: five time-balanced legs,
60-minute cap each) fanned back into a bare `e2e` job because that is the
name the main-branch ruleset requires, `packaging` (`python3 -m build
--no-isolation`, `twine check --strict`, `verify_wheel_data.py`,
`build_deb.sh`), `ppa-source` (noble in the noble packaging image, resolute in
full; unsigned, checks the upload set exists), `rpm` (Fedora image: SRPM,
rpmlint, rebuild with `%check` = desktop-file + AppStream validation, `dnf
install`, path assertions), `conformance` (the full image: the kit's own
unit tests, then `scripts/run_conformance.py --skip-family sandbox`, the
kit against a scratch service of the checkout with `COLLINS_KEEPER=none` and
the fake claude as its `claude`; no bubblewrap on the runner, so that family
is left out, and no gh, so the one `prs` check that calls it skips itself),
`verify-versions`, `docs` (bare runner, Node 22:
`npm run docs:build` in `docs/`, the same build `docs.yml` deploys from —
here so a broken page fails the PR, since the deploy only runs on push to
main and its red run appears in no PR's checks).

`.github/docker/ci.Dockerfile` is **the one canonical list of build
dependencies** — add a build-dep there, not in a workflow. Three stages/tags
named by the first 12 hex of `hashFiles(Dockerfile)`: `:<hash>` (resolute
full: packaging toolchain + GTK/Xvfb/dbus), `:<hash>-noble-pkg` (ubuntu:24.04,
packaging only), `:<hash>-fedora-pkg` (fedora:latest, root). Nothing rebuilds
on its own; bump the `refreshed:` date to pick up package updates. The
package is public — no credentials to pull. The other workflows: `docs.yml`
(VitePress → GitHub Pages), `claude.yml` / `claude-code-review.yml` (the
review bot; it reads CI through `gh run` and needs `actions: read` in both
`permissions:` and `additional_permissions:`; both track `@v1` again, the
v1.0.218 installer break (anthropics/claude-code-action issue 1817) being gone
by v1.0.289; `claude.yml` tells Claude it can't build or test on the runner
and must post through `update_claude_comment` before finishing, since runs
that tried ended green with the review never posted), `release.yml` (on `v*` tags,
also `workflow_dispatch` with a `tag` input to re-drive a shipped tag from a
branch carrying a fix — a tag's run is frozen on the workflow file as it was).

## Footguns

- The e2e job shows up late in `gh pr checks`; green means `e2e` listed and
  passed.
- **Wait for a PR's CI with `python3 scripts/wait_pr_checks.py <pr>`**
  (`--timeout`, `--interval`, `--require NAME`, `--commit SHA`), not
  `gh pr checks --watch`, which goes by a check's status and never returns
  when GitHub leaves a finished job's at `in_progress` (the `lint` job of
  run 46544766459). Here a check is over when it has a conclusion and
  `e2e` must be listed before the run counts as over. Exit 0 passed, 1
  failed (also a timeout with a failure already in), 3 conflicting or
  closed, 124 timeout, 4 `gh` failing six polls running. Two suites with
  one job name on a commit are two checks. Its judging is `judge()`,
  pinned by `tests/test_wait_pr_checks.py`.
- `ppa-source` and `rpm` exist so a missing build-dep or renamed runtime
  package fails a PR, not a published tag (v0.1.1's PPA leg died on a missing
  `build-essential` with the tag already out).
- The contents API 404s under a symlinked directory (`collins/icons`); use
  the `data/` path for raw fetches.
- `release.yml`'s `ppa` job refuses when `debian/changelog` disagrees with
  the tag and skips a series Launchpad already has; `copr` fails on a spec
  `Version:` mismatch and skips an already-built version.
- Pushing `.github/workflows/` needs the `workflow` scope: HTTPS with gh's
  token is rejected; plain ssh `git push origin` works.
- Docker on this machine: the worktree guard refuses commands mounting the
  main repo path; run docker through a wrapper script under `~/.cache`.
- `git archive` roots at the cwd — run it from the repo root.
- Never re-draft a PR the user marked ready (`gh pr ready --undo`).

Related: `release-branch-skill`, `ship-release-skill`, `collins-testing`.
