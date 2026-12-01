#!/usr/bin/env python3
"""Wait for a pull request's CI and say how it ended.

    python3 scripts/wait_pr_checks.py <pr> [--timeout 3600] [--interval 10]
                                           [--require e2e]
    python3 scripts/wait_pr_checks.py --commit <sha>    # a commit's checks, no PR

What `gh pr checks <pr> --watch` is for, minus the two ways it never
returns on this repository:

- **A finished job GitHub still calls in progress.** A check run's `status`
  and its `conclusion` are two fields, and GitHub has left the first at
  `in_progress` on a job whose `conclusion` was `success` and whose run was
  `completed` (2026-12-01, the `lint` job of run 46544766459: finished in
  8 s, still `in_progress` an hour later; 1 job in the 794 of the last 100
  runs). The pull request's page goes by the conclusion and shows the check
  green. `gh pr checks` goes by the status, lists it `pending` and watches
  on, for as long as it is let. Here a check is finished **when it has a
  conclusion**, whatever its status says, and the final table marks the ones
  GitHub has not caught up on.
- **A conflicting pull request.** Workflows run against the merge of head
  and base; with a conflict there is no merge, no run is ever queued, and
  "no checks reported" is all a watch can say. That is exit 3 here, at once.

And the one way it returns too early: the e2e jobs are queued after the
image job, so a watch started right after a push can see every check that
is listed pass before `e2e` is listed at all. `--require` names the checks
that must be there before the run counts as over (default: `e2e`).

It asks for the pull request and for its head commit's check runs once per
interval: two REST calls, 720 an hour at the default 10 s against a limit of
5000. A push while it waits moves it to the new head.

Only check runs are read, which is everything GitHub Actions reports; a
commit status posted by some other service is not looked at.

Exit status: 0 every check passed (or was skipped), 1 a check failed (also
when the timeout came with a failure already in), 3 the pull request
conflicts with its base or is closed, 124 the timeout came first with no
failure known (the table says what was still open), 4 `gh` kept failing.
2 is argparse's, a bad command line.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time

# A conclusion that leaves the pull request mergeable as far as this check
# goes; anything else that is a conclusion at all is a failure.
PASSING = frozenset({"success", "skipped", "neutral"})

WAITING, PASSED, FAILED = "waiting", "passed", "failed"

# How many polls in a row `gh` may fail before the wait gives up (a network
# blip or a 502 is one poll, not the end of the wait).
MAX_GH_FAILURES = 6


def latest_runs(check_runs: list) -> list[dict]:
    """One check run per name **and check suite**, the newest: a re-run job
    is a second run of the same name in the same suite, and only the newer
    one says how the check stands. Two suites on one commit are two
    checks, whatever their jobs are called (ci.yml runs on push and on
    pull_request, so a pull request from a release branch has every job
    twice; a tagged commit has `rpm` from two workflows): a failure in one
    is never hidden by a pass in the other."""
    newest: dict[tuple[int, str], dict] = {}
    for run in check_runs:
        if not isinstance(run, dict) or not isinstance(run.get("name"), str):
            continue
        key = (_suite_id(run), run["name"])
        held = newest.get(key)
        if held is None or _run_id(run) > _run_id(held):
            newest[key] = run
    return [newest[key] for key in sorted(newest, key=lambda k: (k[1], k[0]))]


def _run_id(run: dict) -> int:
    rid = run.get("id")
    return rid if isinstance(rid, int) else 0


def _suite_id(run: dict) -> int:
    suite = run.get("check_suite")
    sid = suite.get("id") if isinstance(suite, dict) else None
    return sid if isinstance(sid, int) else 0


def failed(runs: list[dict]) -> bool:
    """Whether a check that is over did not pass."""
    return any(finished(run) and run["conclusion"] not in PASSING for run in runs)


def finished(run: dict) -> bool:
    """Whether the check is over: it has a conclusion. The status is not
    asked, since GitHub can leave it behind (the module docstring)."""
    return isinstance(run.get("conclusion"), str) and bool(run["conclusion"])


def stale(run: dict) -> bool:
    """A finished check whose status GitHub has not moved to completed:
    what `gh pr checks` lists as pending for ever."""
    return finished(run) and run.get("status") != "completed"


def judge(check_runs: list, required: tuple[str, ...] = ()) -> tuple[str, list[dict]]:
    """How a head commit's checks stand: (WAITING | PASSED | FAILED, the
    runs judged, one per name).

    Waiting while there is no check at all, while a *required* name is not
    listed yet, or while any listed check has no conclusion. Every check is
    waited for before a failure is reported, so the table is the whole run.
    """
    runs = latest_runs(check_runs)
    names = {run["name"] for run in runs}
    if not runs or any(name not in names for name in required):
        return WAITING, runs
    if not all(finished(run) for run in runs):
        return WAITING, runs
    return (FAILED if failed(runs) else PASSED), runs


def table(runs: list[dict], required: tuple[str, ...] = ()) -> str:
    """The runs as lines of name and verdict, the missing required ones
    last."""
    width = max([len(run["name"]) for run in runs] + [len(name) for name in required] + [4])
    lines = []
    for run in runs:
        if not finished(run):
            verdict = str(run.get("status") or "unknown")
        elif stale(run):
            verdict = f"{run['conclusion']}  (GitHub still reports status {run.get('status')})"
        else:
            verdict = run["conclusion"]
        lines.append(f"{run['name']:<{width}}  {verdict}")
    listed = {run["name"] for run in runs}
    lines += [f"{name:<{width}}  not listed yet" for name in required if name not in listed]
    return "\n".join(lines)


def progress(runs: list[dict], required: tuple[str, ...]) -> str:
    done = sum(1 for run in runs if finished(run))
    missing = [name for name in required if name not in {run["name"] for run in runs}]
    text = f"{done}/{len(runs)} checks finished"
    if missing:
        text += ", waiting for " + ", ".join(missing) + " to be listed"
    return text


# -- gh -----------------------------------------------------------------------------


class GhError(Exception):
    pass


def _gh_api(path: str) -> object:
    try:
        result = subprocess.run(
            ["gh", "api", path],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GhError(str(exc)) from exc
    if result.returncode != 0:
        said = (result.stderr or result.stdout).strip().splitlines()
        raise GhError(said[-1] if said else f"gh api {path}: exit {result.returncode}")
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise GhError(f"gh api {path}: not JSON") from exc


def pull_request(number: int) -> dict:
    pr = _gh_api(f"repos/{{owner}}/{{repo}}/pulls/{number}")
    if not isinstance(pr, dict) or not isinstance(pr.get("head"), dict):
        raise GhError("unexpected pull request reply")
    return pr


def check_runs(sha: str) -> list:
    runs: list = []
    page = 1
    while page <= 10:
        reply = _gh_api(f"repos/{{owner}}/{{repo}}/commits/{sha}/check-runs?per_page=100&page={page}")
        batch = reply.get("check_runs") if isinstance(reply, dict) else None
        if not isinstance(batch, list):
            raise GhError("unexpected check-runs reply")
        runs += batch
        if len(batch) < 100:
            break
        page += 1
    return runs


# -- the wait -----------------------------------------------------------------------


def wait(
    number: int | None,
    timeout: float,
    interval: float,
    required: tuple[str, ...],
    commit: str = "",
) -> int:
    """Poll until the checks are over. *number* is the pull request, whose
    head is followed; with *commit* instead, that commit's checks are
    judged and no pull request is asked about."""
    deadline = time.monotonic() + timeout
    failures = 0
    said = None
    runs: list[dict] = []
    head = ""
    while True:
        try:
            sha = commit
            if number is not None:
                pr = pull_request(number)
                if pr.get("state") != "open":
                    print(f"pull request {number} is {pr.get('state')}: nothing to wait for")
                    return 3
                sha = pr["head"].get("sha") or ""
                if pr.get("mergeable") is False:
                    # No merge commit, so no workflow run is queued for a
                    # push made now. A base that moved after the checks ran
                    # leaves the ones this head already has: show them.
                    had = latest_runs(check_runs(sha)) if sha else []
                    if had:
                        print(table(had))
                        print(
                            f"pull request {number} conflicts with its base: the checks "
                            "above ran before it did; no new run starts until it is rebased"
                        )
                    else:
                        print(
                            f"pull request {number} conflicts with its base: "
                            "CI will not start until it is rebased"
                        )
                    return 3
            if sha != head:
                head = sha
                runs = []  # the last head's table says nothing about this one
                print(f"head {head[:12]}", flush=True)
            state, runs = judge(check_runs(head), required)
            failures = 0
        except GhError as exc:
            failures += 1
            print(f"gh: {exc}", file=sys.stderr, flush=True)
            if failures >= MAX_GH_FAILURES:
                print(f"gave up after {failures} failed polls")
                return 4
            state = WAITING
        if state != WAITING:
            print(table(runs, required))
            print(f"checks {state} at {head[:12]}")
            return 0 if state == PASSED else 1
        line = progress(runs, required)
        if line != said:
            said = line
            print(line, flush=True)
        if time.monotonic() + interval > deadline:
            print(table(runs, required))
            if failed(runs):
                # A caller that branches on the status must not read a
                # known failure as "still running".
                print(f"timed out after {int(timeout)} s at {head[:12]}, with a failed check")
                return 1
            print(f"timed out after {int(timeout)} s at {head[:12]}")
            return 124
        time.sleep(interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("pr", type=int, nargs="?", help="the pull request's number")
    parser.add_argument("--commit", default="", metavar="SHA", help="judge this commit's checks instead")
    parser.add_argument("--timeout", type=float, default=3600, help="seconds to wait (default 3600)")
    parser.add_argument("--interval", type=float, default=10, help="seconds between polls (default 10)")
    parser.add_argument(
        "--require",
        action="append",
        default=None,
        metavar="NAME",
        help="a check that must be listed before the run counts as over (repeatable; default: e2e)",
    )
    parser.add_argument("--no-require", action="store_true", help="require no check by name")
    args = parser.parse_args(argv)
    required = () if args.no_require else tuple(args.require or ["e2e"])
    if (args.pr is None) == (not args.commit):
        parser.error("give a pull request number or --commit SHA, one of them")
    return wait(args.pr, args.timeout, max(args.interval, 1), required, commit=args.commit)


if __name__ == "__main__":
    sys.exit(main())
