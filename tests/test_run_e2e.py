"""scripts/run_e2e.py's --shard deal: every check lands in exactly one
shard, the shards are balanced by the weight table, and a check the table
has never heard of still runs somewhere."""

import argparse
import importlib.util
import os

import pytest

_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "scripts", "run_e2e.py",
)
_spec = importlib.util.spec_from_file_location("run_e2e", _PATH)
run_e2e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_e2e)


def _all_checks():
    return run_e2e.discover(only=[])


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
    for path in _all_checks():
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
