"""The suite starts no `claude` and no `gh` of the machine's (`conftest._start_no_real_cli`)."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from collins import prstatus
from collins.service import keeper

# Every way this process, or a child it forks, starts a program; each answers
# "refused" for the error a missing one gives.
ROADS = """
import os, subprocess, sys, threading

def forked(start):
    pid = os.fork()
    if pid == 0:
        try:
            start()
        except FileNotFoundError:
            os._exit(3)
        finally:
            os._exit(4)
    if os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 3:
        raise FileNotFoundError

roads = {
    "run": lambda: subprocess.run(["claude"]),
    "path": lambda: subprocess.run([CLI]),
    "posix_spawn": lambda: os.waitpid(os.posix_spawn(CLI, ["claude"], os.environ), 0),
    "execvpe": lambda: forked(lambda: os.execvpe("claude", ["claude"], os.environ)),
    "execv": lambda: forked(lambda: os.execv(CLI, ["claude"])),
}
"""


@pytest.fixture
def machines_cli(monkeypatch):
    """A `claude` first on PATH that no test staged, as a dev box's own is, and
    the file it writes when it is started."""
    directory = Path(tempfile.mkdtemp(prefix="cli-"))
    cli, started = directory / "claude", directory / "started"
    cli.write_text(f"#!/bin/sh\necho x >> {started}\n")
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    yield cli, started
    shutil.rmtree(directory)


def test_no_road_of_this_process_starts_it(machines_cli):
    cli, started = machines_cli
    scope = {"CLI": str(cli)}
    exec(ROADS, scope)
    for start in scope["roads"].values():
        with pytest.raises(FileNotFoundError):
            start()
    with pytest.raises(FileNotFoundError):
        keeper.spawn_on_pty(["claude"], "/", dict(os.environ), 80, 24)
    assert not started.exists()


def test_nor_the_machines_gh(machines_cli):
    """What a service core's check, a PR's status and an action are run with."""
    cli, started = machines_cli
    gh = cli.with_name("gh")
    shutil.copy(cli, gh)
    assert shutil.which("gh") == str(gh)
    assert prstatus.gh_json(["api", "user"]) is None
    with pytest.raises(FileNotFoundError):
        subprocess.run(["gh", "auth", "token"])
    assert not started.exists()


def test_a_thread_that_outlives_its_test_does_not_either(machines_cli):
    """With no test running and no fixture set up, as between two tests and
    after the last: a title run is on a thread of its own."""
    cli, started = machines_cli
    code = (
        f"import sys; sys.path[:0] = {[str(Path(__file__).parent), str(Path(__file__).parent.parent)]!r}\n"
        f"import conftest\nCLI = {str(cli)!r}\n{ROADS}\n"
        "def late():\n"
        "    for name, start in roads.items():\n"
        "        try:\n"
        "            start()\n"
        "        except FileNotFoundError:\n"
        "            print(name)\n"
        "thread = threading.Thread(target=late)\nthread.start()\nthread.join()\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.split() == ["run", "path", "posix_spawn", "execvpe", "execv"], done.stderr
    assert not started.exists()


def test_one_a_test_staged_is_started(tmp_path):
    cli = tmp_path / "claude"
    cli.write_text("#!/bin/sh\necho staged\n")
    cli.chmod(0o755)
    assert subprocess.run([str(cli)], capture_output=True, text=True).stdout == "staged\n"
