"""scripts/run_e2e.py's --shard deal: every check lands in exactly one
shard, the shards are balanced by the weight table, and a check the table
has never heard of still runs somewhere. And what a check is run in: its
environment, and nothing it started left running once it is over."""

import argparse
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from collins import usage

_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "scripts", "run_e2e.py",
)
_spec = importlib.util.spec_from_file_location("run_e2e", _PATH)
run_e2e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_e2e)


def _all_checks():
    return run_e2e.discover(only=[])


def _what_builds_a_window():
    """The checks, with the module that builds it for several."""
    return [*_all_checks(), os.path.join(run_e2e.SCRIPTS_DIR, "widgetleak.py")]


def test_shards_partition_the_suite():
    checks = _all_checks()
    assert len(checks) > 4
    dealt = [run_e2e.shard(checks, i, 4) for i in (1, 2, 3, 4)]
    assert sorted(sum(dealt, [])) == sorted(checks)
    # Each shard keeps discover()'s order, so a run prints them the way
    # the unsharded suite would.
    for part in dealt:
        assert part == [p for p in checks if p in part]


def test_shards_balance_by_time():
    checks = _all_checks()
    loads = [
        sum(map(run_e2e.check_seconds, run_e2e.shard(checks, i, 4)))
        for i in (1, 2, 3, 4)
    ]
    # LPT can't beat "heaviest single check" and the table's tail is small;
    # anything wider than the heaviest check is a mis-deal.
    heaviest = max(map(run_e2e.check_seconds, checks))
    assert max(loads) - min(loads) <= heaviest


def test_every_weighted_check_still_exists():
    names = {os.path.basename(p) for p in _all_checks()}
    stale = set(run_e2e.CHECK_SECONDS) - names
    assert not stale, f"CHECK_SECONDS names checks that are gone: {stale}"


def test_every_check_with_a_window_puts_the_github_card_away():
    """The "better with the GitHub CLI" card opens over a window 1.5 s after
    it does wherever `gh` is missing or signed out (CI), takes the keyboard,
    and holds the main loop while software GL draws it. A check that builds an
    `App()` seeds it dismissed; check_welcome.py replaces `ghwelcome.
    maybe_show` instead, its order being what it checks.

    A search of the text, no more: it does not see an `App(...)` built with
    arguments, and the setting's name anywhere in the file, a comment
    included, satisfies it."""
    missing = []
    for path in _what_builds_a_window():
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        if "App()" in source and "gh_welcome_dismissed" not in source:
            missing.append(os.path.basename(path))
    assert missing == ["check_welcome.py"]


def test_unweighted_check_is_dealt_once():
    checks = _all_checks() + [os.path.join(run_e2e.SCRIPTS_DIR, "check_zz_new.py")]
    homes = [i for i in (1, 2, 3, 4) if checks[-1] in run_e2e.shard(checks, i, 4)]
    assert len(homes) == 1
    assert run_e2e.check_seconds(checks[-1]) == run_e2e.DEFAULT_SECONDS


def test_a_check_that_exits_77_is_skipped_not_failed(tmp_path):
    """The autotools convention: a check that can't run where it finds
    itself (check_sandbox_launch.py in a container with no user namespace
    for bubblewrap) says so with exit 77, and the suite reports a skip
    rather than retrying it and going red."""
    script = tmp_path / "check_skips.py"
    script.write_text("import sys\nprint('SKIP  no box here')\nsys.exit(77)\n")
    status, _secs = run_e2e.run_check(str(script), timeout=60, use_dbus=False)
    assert status == "skip"
    script.write_text("import sys\nsys.exit(0)\n")
    assert run_e2e.run_check(str(script), timeout=60, use_dbus=False)[0] == "pass"
    script.write_text("import sys\nsys.exit(1)\n")
    assert run_e2e.run_check(str(script), timeout=60, use_dbus=False)[0] == "fail"


def test_one_shard_is_the_whole_suite():
    checks = _all_checks()
    assert run_e2e.shard(checks, 1, 1) == checks


def test_deal_is_deterministic():
    checks = _all_checks()
    assert run_e2e.shard(checks, 2, 4) == run_e2e.shard(list(checks), 2, 4)
    assert set(run_e2e.shard(checks, 2, 4)) == set(run_e2e.shard(checks[::-1], 2, 4))


@pytest.mark.parametrize("bad", ["0/4", "5/4", "1/0", "x", "1", "1/4/2"])
def test_parse_shard_rejects(bad):
    with pytest.raises(argparse.ArgumentTypeError):
        run_e2e.parse_shard(bad)


def test_parse_shard():
    assert run_e2e.parse_shard("3/4") == (3, 4)


def test_every_check_gets_a_scratch_uploads_directory_of_its_own(tmp_path, monkeypatch):
    """A check's service judges upload directories by its staged sessions,
    so the runner never leaves it on the user's real uploads root: a
    scratch `COLLINS_UPLOADS_DIR` per run of a check, removed afterwards.
    One the environment names (the headless wrapper sets one for the whole
    run) is the parent of each check's own, never shared between checks:
    `check_composer_paste.py` and `check_drop_upload.py` count the pending
    uploads, and under one wrapper each found the other's."""
    out = tmp_path / "seen"
    script = tmp_path / "check_env.py"
    script.write_text(
        "import os, sys\n"
        "d = os.environ.get('COLLINS_UPLOADS_DIR', '')\n"
        f"open({str(out)!r}, 'w').write(d + '\\n' + str(os.path.isdir(d)))\n"
    )
    monkeypatch.delenv("COLLINS_UPLOADS_DIR", raising=False)
    assert run_e2e.run_check(str(script), timeout=60, use_dbus=False)[0] == "pass"
    scratch, existed = out.read_text().split("\n")
    assert scratch and existed == "True" and not os.path.exists(scratch)
    mine = tmp_path / "mine"
    mine.mkdir()
    monkeypatch.setenv("COLLINS_UPLOADS_DIR", str(mine))
    assert run_e2e.run_check(str(script), timeout=60, use_dbus=False)[0] == "pass"
    first, existed = out.read_text().split("\n")
    assert os.path.dirname(first) == str(mine) and existed == "True"
    assert not os.path.exists(first) and mine.is_dir()
    assert run_e2e.run_check(str(script), timeout=60, use_dbus=False)[0] == "pass"
    second = out.read_text().split("\n")[0]
    assert os.path.dirname(second) == str(mine) and second != first
    # A parent that does not exist yet is made, not refused.
    monkeypatch.setenv("COLLINS_UPLOADS_DIR", str(tmp_path / "later" / "uploads"))
    assert run_e2e.run_check(str(script), timeout=60, use_dbus=False)[0] == "pass"
    assert out.read_text().split("\n")[1] == "True"


def _run(script, source, **kwargs):
    script.write_text(source)
    return run_e2e.run_check(str(script), use_dbus=False, **{"timeout": 60, **kwargs})[0]


def test_no_check_asks_the_desktops_portals(tmp_path, monkeypatch):
    """A portal that does not answer holds a GTK start for 25 s a question.
    Each library has a switch of its own; what `GDK_DEBUG` said is kept."""
    out = tmp_path / "seen"
    source = (
        "import os\n"
        f"open({str(out)!r}, 'w').write(os.environ['ADW_DISABLE_PORTAL'] + os.environ['GDK_DEBUG'])\n"
    )
    monkeypatch.delenv("GDK_DEBUG", raising=False)
    assert _run(tmp_path / "check_env.py", source) == "pass"
    assert out.read_text() == "1no-portals"
    monkeypatch.setenv("GDK_DEBUG", "events")
    assert _run(tmp_path / "check_env.py", source) == "pass"
    assert out.read_text() == "1events,no-portals"


def test_a_check_hears_a_hang_up_under_nohup_too(tmp_path):
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        source = "import signal, sys\nsys.exit(signal.getsignal(signal.SIGHUP) != signal.SIG_DFL)\n"
        assert _run(tmp_path / "check_hup.py", source) == "pass"
    finally:
        signal.signal(signal.SIGHUP, before)


# A check that starts a process in a session of its own, deaf to a hang-up,
# as a fake `claude` was left under `nohup`; its pid goes to a file.
_LEAVES_ONE = """
import signal, subprocess, sys, time
signal.signal(signal.SIGHUP, signal.SIG_IGN)
left = subprocess.Popen(["sleep", "300"], start_new_session=True)
open(sys.argv[0] + ".pid", "w").write(str(left.pid))
"""


@pytest.mark.parametrize(
    ("ends", "status"), [("", "pass"), ("sys.exit(1)", "fail"), ("time.sleep(300)", "timeout")]
)
def test_what_a_check_leaves_running_is_ended_with_it(tmp_path, monkeypatch, capsys, ends, status):
    """However it ends. Only its own: a process started beside it lives on."""
    monkeypatch.setattr(run_e2e, "LEFTOVER_WAIT_S", 0.2)
    script = tmp_path / "check_leaves.py"
    beside = subprocess.Popen(["sleep", "300"])
    try:
        assert _run(script, _LEAVES_ONE + ends, timeout=60 if status != "timeout" else 3) == status
        pid = (tmp_path / "check_leaves.py.pid").read_text()
        assert f"left running, ended: {pid} sleep 300" in capsys.readouterr().out
        deadline = time.monotonic() + 5
        while _runs(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not _runs(pid)
        assert beside.poll() is None
    finally:
        beside.kill()
        beside.wait()


def _runs(pid):
    """Not gone, nor a zombie (CI's container has no init to reap one)."""
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_a_check_that_leaves_nothing_waits_for_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run_e2e, "LEFTOVER_WAIT_S", 60.0)
    start = time.monotonic()
    assert _run(tmp_path / "check_clean.py", "") == "pass"
    assert time.monotonic() - start < 30 and "left running" not in capsys.readouterr().out


# A check started under `nohup`, killed outright once a session runs on its
# keeper: a shell with a job in a process group of its own, as an interactive
# one runs `claude`. Prints the job's pid.
_KILLED = """
import os, signal, sys, time
signal.signal(signal.SIGHUP, signal.SIG_IGN)
sys.path[:0] = [sys.argv[1]]
import e2e_service
from collins.api import server
from collins.service import keeper
app_id = os.environ["COLLINS_APP_ID"]
e2e_service.start_keeper(app_id, dict(os.environ))
client = keeper.KeeperClient(server.keeper_socket_path(app_id))
client.connect()
pid, _master = client.spawn(1, ["bash", "-ic", "sleep 300; :"], "/", dict(os.environ), 80, 24)
deadline = time.monotonic() + 20
def job():
    # Not just the first child there is: the shell reads the system's bashrc
    # before its command, and each `$( )` in there is a child too, soon gone.
    for child in open(f"/proc/{pid}/task/{pid}/children").read().split():
        try:
            if open(f"/proc/{child}/comm").read().strip() == "sleep":
                return child
        except OSError:
            pass
while not (sleep := job()):
    if time.monotonic() > deadline:
        sys.exit("20 s and the shell runs no sleep")
    time.sleep(0.02)
print(sleep, flush=True)
os.kill(os.getpid(), signal.SIGKILL)
"""


def test_a_killed_check_takes_its_sessions_along_under_nohup_too(tmp_path, short_runtime):
    env = {**os.environ, "COLLINS_APP_ID": "com.example.E2EKilled", "HOME": str(tmp_path)}
    run = subprocess.run(
        [sys.executable, "-c", _KILLED, run_e2e.SCRIPTS_DIR],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert run.returncode == -signal.SIGKILL, run.stderr
    job = run.stdout.strip()
    deadline = time.monotonic() + 10
    while _runs(job) and time.monotonic() < deadline:
        time.sleep(0.05)
    left = _runs(job)
    if left:
        os.kill(int(job), signal.SIGKILL)
    assert not left, "the job outlived the check that started it"


_LOGIN = ("COLLINS_USAGE_FIXTURE", "COLLINS_CLAUDE_CREDENTIALS")


@pytest.mark.parametrize("own", [{}, {_LOGIN[0]: "/mine/usage.json"}, {_LOGIN[1]: "/mine/login.json"}])
def test_no_check_asks_anthropic_with_the_users_login(short_runtime, own):
    """What a check's service is started with, once the check has imported
    `e2e_service`: a fixture for the usage panel and a login that isn't there,
    but for what the check named itself. One about a login of its own is left
    with no fixture."""
    env = {k: v for k, v in os.environ.items() if k not in _LOGIN}
    told = "import e2e_service, os, sys; print(*map(os.environ.get, sys.argv[1:]))"
    said = subprocess.run(
        [sys.executable, "-c", told, *_LOGIN],
        env={**env, **own, "PYTHONPATH": run_e2e.SCRIPTS_DIR}, capture_output=True, text=True, check=True,
    )  # fmt: skip
    fixture, login = said.stdout.split()
    if _LOGIN[1] in own:
        assert (fixture, login) == ("None", "/mine/login.json")
        return
    assert not os.path.exists(login)
    if own:
        assert fixture == "/mine/usage.json"
    else:
        with open(fixture, encoding="utf-8") as fh:
            assert usage.parse_snapshot(json.load(fh), subscription="fixture").bars == []


def test_every_check_with_a_window_starts_its_service_through_the_harness():
    """`e2e_service` is where a check is kept off the user's login, and its
    runtime directory, its processes and its end are looked after."""
    without = []
    for path in _what_builds_a_window():
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        if "App()" in source and "import e2e_service" not in source:
            without.append(os.path.basename(path))
    assert without == ["check_remote_connecting.py"], "(which has no service at all)"
