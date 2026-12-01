"""scripts/wait_pr_checks.py's reading of a commit's check runs: a check is
over when it has a conclusion, whatever GitHub says its status is, and the
run is over only once the checks that are queued late are listed."""

import importlib.util
import os

import pytest

_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "scripts", "wait_pr_checks.py",
)
_spec = importlib.util.spec_from_file_location("wait_pr_checks", _PATH)
wait_pr_checks = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wait_pr_checks)

WAITING, PASSED, FAILED = wait_pr_checks.WAITING, wait_pr_checks.PASSED, wait_pr_checks.FAILED


def run(name, status="completed", conclusion="success", rid=1, suite=1):
    return {
        "id": rid,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "check_suite": {"id": suite},
    }


def test_a_finished_job_github_still_calls_in_progress_is_finished():
    """The case this script exists for (2026-12-01, the lint job of run
    46544766459): conclusion success, status in_progress an hour later.
    `gh pr checks --watch` waits on it for ever."""
    stuck = run("lint", status="in_progress")
    state, runs = wait_pr_checks.judge([stuck, run("e2e"), run("test")], ("e2e",))
    assert state == PASSED
    assert wait_pr_checks.finished(stuck) and wait_pr_checks.stale(stuck)
    listing = wait_pr_checks.table(runs, ("e2e",))
    assert "lint  success  (GitHub still reports status in_progress)" in listing


def test_a_stuck_status_does_not_hide_a_failure():
    state, _runs = wait_pr_checks.judge(
        [run("lint", status="in_progress", conclusion="failure"), run("e2e")], ("e2e",)
    )
    assert state == FAILED


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "pending", "requested"])
def test_a_check_with_no_conclusion_is_waited_for(status):
    state, runs = wait_pr_checks.judge([run("test", status=status, conclusion=None), run("e2e")], ("e2e",))
    assert state == WAITING
    assert not wait_pr_checks.finished(runs[1])
    assert f"test  {status}" in wait_pr_checks.table(runs)


def test_no_checks_at_all_is_waiting():
    assert wait_pr_checks.judge([], ()) == (WAITING, [])
    assert wait_pr_checks.judge([], ("e2e",)) == (WAITING, [])


def test_everything_listed_passing_is_not_over_before_the_late_check_is_listed():
    """The e2e jobs are queued after the image job: a watch started right
    after a push sees lint and docs pass before e2e exists."""
    early = [run("lint"), run("docs"), run("image / image")]
    state, runs = wait_pr_checks.judge(early, ("e2e",))
    assert state == WAITING
    assert "e2e            not listed yet" in wait_pr_checks.table(runs, ("e2e",))
    assert wait_pr_checks.progress(runs, ("e2e",)) == "3/3 checks finished, waiting for e2e to be listed"
    assert wait_pr_checks.judge(early, ())[0] == PASSED
    assert wait_pr_checks.judge([*early, run("e2e")], ("e2e",))[0] == PASSED


@pytest.mark.parametrize("conclusion", ["success", "skipped", "neutral"])
def test_conclusions_that_pass(conclusion):
    assert wait_pr_checks.judge([run("a", conclusion=conclusion)])[0] == PASSED


@pytest.mark.parametrize(
    "conclusion", ["failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale", "odd"]
)
def test_any_other_conclusion_fails(conclusion):
    assert wait_pr_checks.judge([run("a", conclusion=conclusion), run("b")])[0] == FAILED


def test_a_failure_is_reported_only_once_every_check_is_over():
    """So the table printed with it is the whole run."""
    runs = [run("lint", conclusion="failure"), run("test", status="in_progress", conclusion=None)]
    assert wait_pr_checks.judge(runs)[0] == WAITING
    runs[1] = run("test")
    assert wait_pr_checks.judge(runs)[0] == FAILED


def test_a_rerun_job_is_judged_by_its_newest_run():
    first = run("test", conclusion="failure", rid=10)
    again = run("test", status="in_progress", conclusion=None, rid=20)
    assert wait_pr_checks.judge([first, again])[0] == WAITING
    assert wait_pr_checks.judge([run("test", rid=20), first])[0] == PASSED
    assert [r["id"] for r in wait_pr_checks.latest_runs([first, again])] == [20]


def test_two_suites_with_one_job_name_are_two_checks():
    """ci.yml runs on push and on pull_request, and a tag has `rpm` from two
    workflows: a newer pass in one suite must not hide a failure in the
    other."""
    older_failure = run("rpm", conclusion="failure", rid=10, suite=1)
    newer_pass = run("rpm", rid=20, suite=2)
    state, runs = wait_pr_checks.judge([older_failure, newer_pass])
    assert state == FAILED
    assert [r["id"] for r in runs] == [10, 20]
    assert wait_pr_checks.table(runs).splitlines() == ["rpm   failure", "rpm   success"]
    # A re-run stays in its suite, and there the newer run does decide.
    assert wait_pr_checks.judge([older_failure, run("rpm", rid=30, suite=1), newer_pass])[0] == PASSED
    # A run with no suite on it is still judged.
    bare = {"id": 1, "name": "x", "status": "completed", "conclusion": "failure"}
    assert wait_pr_checks.judge([bare])[0] == FAILED


def test_entries_that_are_not_check_runs_are_dropped():
    runs = wait_pr_checks.latest_runs([None, "x", {"id": 1}, {"name": 7}, run("ok")])
    assert [r["name"] for r in runs] == ["ok"]


def test_an_empty_conclusion_is_no_conclusion():
    assert not wait_pr_checks.finished(run("a", conclusion=""))
    assert not wait_pr_checks.finished(run("a", conclusion=None))
    assert not wait_pr_checks.stale(run("a", status="in_progress", conclusion=None))
    assert not wait_pr_checks.stale(run("a"))


def test_the_wait_judges_what_gh_answers(monkeypatch):
    """The loop over a fake gh: a conflicting pull request ends at once, a
    closed one too, a push moves the wait to the new head, and a stuck
    status ends the wait the moment the check has its conclusion."""
    replies = iter([
        ({"state": "open", "mergeable": None, "head": {"sha": "a" * 40}},
         [run("lint", status="in_progress", conclusion=None)]),
        ({"state": "open", "mergeable": True, "head": {"sha": "b" * 40}},
         [run("lint", status="in_progress"), run("e2e")]),
    ])
    current = {}

    def pull_request(_number):
        current["pr"], current["runs"] = next(replies)
        return current["pr"]

    asked = []

    def check_runs(sha):
        asked.append(sha)
        return current["runs"]

    monkeypatch.setattr(wait_pr_checks, "pull_request", pull_request)
    monkeypatch.setattr(wait_pr_checks, "check_runs", check_runs)
    monkeypatch.setattr(wait_pr_checks.time, "sleep", lambda _s: None)
    assert wait_pr_checks.wait(7, 60, 1, ("e2e",)) == 0
    assert asked == ["a" * 40, "b" * 40]

    for pr in (
        {"state": "open", "mergeable": False, "head": {"sha": "c" * 40}},
        {"state": "closed", "mergeable": None, "head": {"sha": "c" * 40}},
    ):
        monkeypatch.setattr(wait_pr_checks, "pull_request", lambda _n, pr=pr: pr)
        assert wait_pr_checks.wait(7, 60, 1, ("e2e",)) == 3


def test_a_conflict_that_came_after_the_checks_still_shows_them(monkeypatch, capsys):
    """A base that moves makes a green pull request conflicting: the answer
    is still "rebase", but never "CI will not start" over checks that ran."""
    pr = {"state": "open", "mergeable": False, "head": {"sha": "c" * 40}}
    monkeypatch.setattr(wait_pr_checks, "pull_request", lambda _n: pr)
    monkeypatch.setattr(wait_pr_checks, "check_runs", lambda _sha: [run("e2e"), run("lint")])
    assert wait_pr_checks.wait(7, 60, 1, ("e2e",)) == 3
    out = capsys.readouterr().out
    assert "e2e   success" in out and "ran before it did" in out
    assert "will not start" not in out
    monkeypatch.setattr(wait_pr_checks, "check_runs", lambda _sha: [])
    assert wait_pr_checks.wait(7, 60, 1, ("e2e",)) == 3
    assert "CI will not start until it is rebased" in capsys.readouterr().out


def test_the_wait_times_out_and_gives_up_on_a_gh_that_keeps_failing(monkeypatch):
    monkeypatch.setattr(wait_pr_checks.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        wait_pr_checks, "check_runs", lambda _sha: [run("test", status="queued", conclusion=None)]
    )
    assert wait_pr_checks.wait(None, 0, 1, (), commit="d" * 40) == 124

    def failing(_sha):
        raise wait_pr_checks.GhError("HTTP 502")

    monkeypatch.setattr(wait_pr_checks, "check_runs", failing)
    assert wait_pr_checks.wait(None, 3600, 1, (), commit="d" * 40) == 4  # not argparse's 2


def test_a_timeout_with_a_failure_already_in_is_a_failure(monkeypatch, capsys):
    """One job failed, another hangs: a caller branching on the status must
    not read that as still running."""
    monkeypatch.setattr(wait_pr_checks.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        wait_pr_checks,
        "check_runs",
        lambda _sha: [run("lint", conclusion="failure"), run("test", status="in_progress", conclusion=None)],
    )
    assert wait_pr_checks.wait(None, 0, 1, (), commit="d" * 40) == 1
    assert "with a failed check" in capsys.readouterr().out
