# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins-service --install-server-units` and `--uninstall-server-units`
(collins.service.units): the two systemd user units for a pip or pipx
install on a box with no GTK, ExecStart pointed at the install's own
commands; and the lookup behind `--check`'s `units:` line."""

from pathlib import Path

import pytest

from collins import desktopentry
from collins.service import units


def _venv(tmp_path, with_collins=False):
    """A pipx venv's bin directory with ~/.local/bin symlinks into it, as
    pipx makes them; a headless install has no window to run as."""
    bin_dir = tmp_path / "venvs" / "collins" / "bin"
    bin_dir.mkdir(parents=True)
    links = tmp_path / "local-bin"
    links.mkdir()
    for name in ("collins-service", "collins-keeper", *(("collins",) if with_collins else ())):
        script = bin_dir / name
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        (links / name).symlink_to(script)
    return bin_dir, links


@pytest.fixture
def systemctl(monkeypatch):
    """What was asked of `systemctl --user`, run nowhere."""
    calls = []
    monkeypatch.setattr(desktopentry, "systemctl_user", lambda *args: calls.append(args))
    return calls


@pytest.mark.parametrize("answer, enabled", [
    ("echo enabled", True),
    ("echo disabled; exit 1", False),
    ("echo not-found; exit 4", False),
    ("echo static", False),
    ("echo masked; exit 1", False),
    ("echo 'Failed to connect to bus' >&2; exit 1", None),
    ("exit 0", None),
    ("echo enabled; exec sleep 30", None),  # no answer in time
])
def test_whether_a_unit_is_enabled(monkeypatch, tmp_path, answer, enabled):
    asked = tmp_path / "asked"
    fake = tmp_path / "bin" / "systemctl"
    fake.parent.mkdir()
    fake.write_text(f'#!/bin/sh\necho "$*" >> {asked}\n{answer}\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:/usr/bin:/bin")
    monkeypatch.setattr(units, "ENABLED_TIMEOUT_S", 1)
    assert units.is_enabled() is enabled
    assert asked.read_text() == "--user is-enabled collins-service.service\n"


def test_whether_a_unit_is_enabled_with_no_systemctl(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert units.is_enabled() is None


def test_install_points_execstart_at_the_running_venv(monkeypatch, tmp_path, systemctl):
    bin_dir, links = _venv(tmp_path)
    # Run through pipx's symlink, nothing on the PATH: the unit names the
    # venv's own commands, not the symlink.
    monkeypatch.setattr(desktopentry.sys, "argv", [str(links / "collins-service"), "--install-server-units"])
    monkeypatch.setattr(desktopentry.shutil, "which", lambda name: None)

    written = units.install_server_units(tmp_path / "share")

    unit_dir = tmp_path / "share" / "systemd" / "user"
    assert written == [unit_dir / units.UNIT, unit_dir / units.KEEPER_UNIT]
    assert f"ExecStart={bin_dir / 'collins-service'}\n" in written[0].read_text()
    assert f"ExecStart={bin_dir / 'collins-keeper'}\n" in written[1].read_text()
    # The shipped templates, nothing enabled by the write.
    assert "KillMode=process" in written[1].read_text()
    # Only the units: no launcher, icon or metainfo, so no GTK is needed.
    assert sorted(p.name for p in (tmp_path / "share").iterdir()) == ["systemd"]
    assert systemctl == [("daemon-reload",)]
    assert units.unit_exec_start(written[0]) == str(bin_dir / "collins-service")


def test_install_quotes_a_path_with_a_space(monkeypatch, tmp_path, systemctl):
    bin_dir, _ = _venv(tmp_path / "my home")
    monkeypatch.setattr(desktopentry.sys, "argv", [str(bin_dir / "collins-service")])
    written = units.install_server_units(tmp_path / "share")
    assert f'ExecStart="{bin_dir / "collins-service"}"\n' in written[0].read_text()
    assert units.unit_exec_start(written[0]) == str(bin_dir / "collins-service")


def test_install_refuses_a_bare_name(monkeypatch, tmp_path, systemctl):
    # `python3 -m collins.service.main` out of a checkout never installed:
    # nothing to point ExecStart at, so nothing is written.
    monkeypatch.setattr(desktopentry.sys, "argv", [str(tmp_path / "main.py")])
    monkeypatch.setattr(desktopentry.shutil, "which", lambda name: None)
    with pytest.raises(FileNotFoundError, match="no installed collins-service"):
        units.install_server_units(tmp_path / "share")
    assert not (tmp_path / "share").exists() and systemctl == []


def test_install_falls_back_to_the_path(monkeypatch, tmp_path, systemctl):
    bin_dir, links = _venv(tmp_path)
    monkeypatch.setattr(desktopentry.sys, "argv", [str(tmp_path / "main.py")])
    monkeypatch.setattr(
        desktopentry.shutil, "which", lambda name: None if name == "collins" else str(links / name)
    )
    written = units.install_server_units(tmp_path / "share")
    assert f"ExecStart={bin_dir / 'collins-keeper'}\n" in written[1].read_text()


def test_install_names_what_the_package_is_missing(monkeypatch, tmp_path, systemctl):
    monkeypatch.setattr(desktopentry, "_PACKAGE", tmp_path / "nowhere")
    with pytest.raises(FileNotFoundError, match="missing from the installed package"):
        units.install_server_units(tmp_path / "share")


def test_install_desktop_still_finds_the_service_beside_collins(monkeypatch, tmp_path):
    bin_dir, links = _venv(tmp_path, with_collins=True)
    monkeypatch.setattr(desktopentry.sys, "argv", [str(links / "collins"), "--install-desktop"])
    monkeypatch.setattr(desktopentry.shutil, "which", lambda name: None)
    assert desktopentry.service_exec_command("collins-keeper") == str(bin_dir / "collins-keeper")


def test_uninstall_disables_then_removes(monkeypatch, tmp_path, systemctl):
    bin_dir, _ = _venv(tmp_path)
    monkeypatch.setattr(desktopentry.sys, "argv", [str(bin_dir / "collins-service")])
    share = tmp_path / "share"
    written = units.install_server_units(share)
    systemctl.clear()

    assert units.uninstall_server_units(share) == written
    assert not any(p.exists() for p in written)
    assert systemctl == [("disable", "--quiet", units.UNIT, units.KEEPER_UNIT), ("daemon-reload",)]
    # Again: nothing there, nothing asked of systemd.
    systemctl.clear()
    assert units.uninstall_server_units(share) == []
    assert systemctl == []


def test_find_unit_follows_the_user_managers_order(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "sys"))
    monkeypatch.delenv("XDG_CONFIG_DIRS", raising=False)
    assert Path("/etc/xdg/systemd/user") not in units.unit_search_dirs()  # only when set
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(tmp_path / "xdg"))
    dirs = units.unit_search_dirs()
    assert dirs[0] == tmp_path / "config" / "systemd" / "user"
    assert dirs[1] == tmp_path / "xdg" / "systemd" / "user"
    assert dirs[2] == Path("/etc/systemd/user")
    assert dirs.index(tmp_path / "data" / "systemd" / "user") < dirs.index(Path("/usr/lib/systemd/user"))
    assert tmp_path / "sys" / "systemd" / "user" in dirs
    monkeypatch.setattr(units, "unit_search_dirs", lambda: [tmp_path / "a", tmp_path / "b"])
    assert units.find_unit("x.service") is None
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "x.service").write_text("[Service]\nExecStart=-/usr/bin/x --flag\n")
    assert units.find_unit("x.service") == tmp_path / "b" / "x.service"
    assert units.unit_exec_start(tmp_path / "b" / "x.service") == "/usr/bin/x"
    assert units.unit_exec_start(tmp_path / "missing") is None


def test_the_verdict_names_the_unit_a_missing_keeper_and_a_stale_execstart(monkeypatch, tmp_path):
    monkeypatch.setattr(units, "unit_search_dirs", lambda: [tmp_path])
    assert units.verdict().startswith("none installed (")
    service = tmp_path / units.UNIT
    keeper = tmp_path / units.KEEPER_UNIT
    program = tmp_path / "collins-service"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    service.write_text(f"[Service]\nExecStart={program}\n")
    assert f"but no {units.KEEPER_UNIT}" in units.verdict()
    keeper.write_text(f"[Service]\nExecStart={program}\n")
    assert units.verdict() == str(service)
    # A pipx venv removed or moved since the units were written.
    program.unlink()
    verdict = units.verdict()
    assert f"runs {program}, which is not installed" in verdict and "--install-server-units" in verdict


@pytest.mark.parametrize(
    "path, expected",
    [
        ("/usr/bin/collins-service", "/usr/bin/collins-service"),
        ("/home/a b/bin/collins-service", '"/home/a b/bin/collins-service"'),
        # systemd's specifier escape, which Desktop Entry quoting leaves alone.
        ("/home/100%/bin/x", "/home/100%%/bin/x"),
        # No `$$`: systemd substitutes variables in the arguments only.
        ("/home/$me/bin/x", "/home/$me/bin/x"),
        ('/home/a"b/x', '"/home/a\\"b/x"'),
    ],
)
def test_exec_start_quoting_round_trips(tmp_path, path, expected):
    assert desktopentry.quote_exec_start(path) == expected
    unit = tmp_path / "x.service"
    unit.write_text(f"[Service]\nExecStart={expected}\n")
    assert units.unit_exec_start(unit) == path


def _layout(monkeypatch, tmp_path):
    """A search path of three directories, the middle one the user's
    data home (where the units are written), the last a package's."""
    config, data, package = tmp_path / "config", tmp_path / "data", tmp_path / "package"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    mine = data / "systemd" / "user"
    monkeypatch.setattr(units, "unit_search_dirs", lambda: [config, mine, package])
    for d in (config, mine, package):
        d.mkdir(parents=True)
    return config, mine, package


def _unit(directory, name, program):
    (directory / name).write_text(f"[Service]\nExecStart={program}\n")


def test_the_verdict_says_a_user_copy_shadows_a_package_s(monkeypatch, tmp_path):
    _, mine, package = _layout(monkeypatch, tmp_path)
    program = tmp_path / "bin"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    for name in units.UNITS:
        _unit(package, name, program)
    assert units.shadowed(units.UNIT) == package / units.UNIT
    assert units.verdict() == str(package / units.UNIT)
    for name in units.UNITS:
        _unit(mine, name, program)
    assert units.verdict() == (
        f"{mine / units.UNIT}, loaded ahead of {package / units.UNIT} "
        "(collins-service --uninstall-server-units goes back to it)"
    )


def test_the_verdict_names_a_mask_and_a_bare_execstart(monkeypatch, tmp_path):
    config, mine, package = _layout(monkeypatch, tmp_path)
    _unit(package, units.UNIT, "/usr/bin/collins-service")
    _unit(package, units.KEEPER_UNIT, "/usr/bin/collins-keeper")
    # `systemctl --user mask`: a link to /dev/null above the package's.
    (config / units.UNIT).symlink_to("/dev/null")
    assert units.find_unit(units.UNIT) == config / units.UNIT
    assert units.verdict().startswith(f"{units.UNIT} is masked (")
    (config / units.UNIT).unlink()
    # The lenient `--install-desktop` writes a bare name when it finds none.
    _unit(mine, units.UNIT, "collins-service")
    _unit(mine, units.KEEPER_UNIT, "collins-keeper")
    assert "runs a bare collins-service, found on systemd's own PATH" in units.verdict()


def test_is_active_reads_systemctl_s_status(monkeypatch):
    # 3 inactive, 4 no such unit; 1 is no user manager to ask (an ssh
    # login with no XDG_RUNTIME_DIR), which says nothing either way.
    for status, expected in ((0, True), (3, False), (4, False), (1, None), (None, None)):
        monkeypatch.setattr(desktopentry, "systemctl_user", lambda *args, s=status: s)
        assert units.is_active() is expected
