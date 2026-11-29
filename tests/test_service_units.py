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
    monkeypatch.setattr(units, "_systemctl", lambda *args: calls.append(args))
    return calls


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
    dirs = units.unit_search_dirs()
    assert dirs[0] == tmp_path / "config" / "systemd" / "user"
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
