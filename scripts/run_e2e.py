#!/usr/bin/env python3
"""Run every e2e check in scripts/check_*.py as one suite.

Each check_*.py is a self-contained end-to-end check: it stages its own
throwaway scratch tree and app id, drives real widgets (and where needed a
real VTE child behind a `claude` shim), and exits non-zero on failure. This
runner is the thin harness that turns those scripts into a suite: it
discovers them, runs them serially — each under its own private D-Bus
session bus when `dbus-run-session` is available, so a check that owns bus
names (check_status_icon.py) never collides with the user's desktop or a
previous check — enforces a per-check timeout, and reports a summary.

A check that fails (or times out) gets exactly one retry; a pass on the
retry is reported as "flaky" and does not fail the suite, so a rare one-off
flake doesn't block a PR while still staying visible in the summary.

The checks need a display. On a dev machine, run the whole suite behind the
headless compositor wrapper so no window ever appears on screen:

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \
        python3 scripts/run_e2e.py

In CI there is no compositor; Xvfb provides the display instead (see
the e2e job in .github/workflows/ci.yml).

Options:
    --only SUBSTR   run only checks whose filename contains SUBSTR
                    (repeatable; a check runs if it matches any)
    --shard I/N     run only the I-th of N time-balanced shards (1-based);
                    CI runs the suite as five of these in parallel
    --timeout SECS  per-check timeout, default 300
    --list          print the discovered checks and exit

Sharding is by measured wall time, not by count: CHECK_SECONDS below holds
each check's seconds from a CI run, and `shard()` deals the checks out
longest-first, each to the shard with the least time so far (LPT), so the
five shards finish together instead of one dragging a 30 s check behind
eight 3 s ones. A check missing from the table (new, or renamed) is dealt
in at DEFAULT_SECONDS — it still runs, in exactly one shard — and gets a
real weight the next time the table is refreshed from a run's logs (the
balance-e2e-shards skill's refresh_weights.py does that and previews the
deal; `--list --shard` here shows one shard's estimate).

Adding a new e2e check means dropping a scripts/check_<name>.py that exits
0 on success — discovery picks it up, no registration step. A check that
can't run where it finds itself exits 77 (SKIP_EXIT) with a printed reason:
it is reported as skipped, never retried, and never fails the suite.
"""

import argparse
import glob
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))

# Seconds per check on CI's runner (ubuntu-latest, Xvfb), from the e2e job
# of run 36323124668 (sandbox/6-live-grants-packaging, 2026-09-27). Weights only — being off by a few
# seconds costs balance, never correctness. Refresh with the
# balance-e2e-shards skill when a check grows or a shard drifts.
CHECK_SECONDS = {
    "check_server_families.py": 74.4,  # run 41350346194 (PR 646)
    "check_remote_connecting.py": 4.5,  # measured locally (PR 696)
    "check_reach_exec.py": 60.0,  # measured locally
    "check_web_listener.py": 43.0,  # measured locally (7 s of it the timeouts it waits for)
    "check_web_sidebar.py": 25.0,  # measured locally
    "check_prefs_web.py": 19.0,  # measured locally
    "check_tabless_tools.py": 15.5,  # measured locally
    "check_tabless_notifications.py": 60.0,  # measured locally
    "check_tabless_presence.py": 45.0,  # measured locally
    "check_reach_launch.py": 10.5,  # measured locally (a skip in CI: no namespace there)
    "check_reach_shell.py": 20.5,  # measured locally (a skip in CI: no namespace there)
    "check_session_env.py": 6.0,  # measured locally
    "check_reach_shell_panel.py": 28.0,  # measured locally (two service restarts)
    "check_reach_chip.py": 58.0,  # measured locally (three service restarts)
    "check_tabless_prs.py": 40.0,  # measured locally
    "check_single_tab.py": 32.0,  # measured locally
    "check_panel_survives.py": 31.0,  # measured locally
    "check_single_tab_text.py": 27.0,  # measured locally
    "check_start_session_worktree.py": 28.5,  # measured locally
    "check_archive_worktree.py": 50.0,  # measured locally
    "check_archive_running.py": 50.0,  # measured locally
    "check_archive_stops.py": 80.0,  # measured locally
    "check_archive_agents.py": 55.0,  # measured locally
    "check_pr_refresh_on_finish.py": 18.5,
    "check_composer_paste_back.py": 18.1,
    "check_sandbox_policy.py": 29.0,
    "check_welcome.py": 16.9,
    "check_new_chat.py": 29.0,
    "check_terminal_tools.py": 14.2,
    "check_git_page.py": 13.8,
    "check_start_session.py": 12.7,
    "check_start_session_headless.py": 32.5,  # measured locally (12 s of it a deadline)
    "check_notifications.py": 10.2,
    "check_show_diff.py": 8.1,
    "check_hide_on_close.py": 8.0,
    "check_background_session.py": 7.9,
    "check_worktree_fallback.py": 7.2,
    "check_pr_body_blocks.py": 7.0,
    "check_git_prefs.py": 6.5,
    "check_notify_command.py": 6.0,
    # Not yet timed on CI: 4.0 s on a dev box under the headless shell.
    "check_termstream_answers.py": 6.0,
    "check_conformance_data.py": 12.0,
    # Not yet timed on CI: 36 to 71 s on a dev box under the headless
    # shell (153 scenarios, every drawn cell read one at a time, each
    # scenario's redraw fed to a second terminal).
    "check_termscreen_parity.py": 60.0,
    # Not yet timed on CI: about 12 s on a dev box under the headless shell.
    "check_attach_redraw.py": 12.0,
    # Not yet timed on CI: 46 s on a dev box under the headless shell (two
    # app launches on one service, a shim, the quit dialog, a relaunch).
    "check_detach_reopen.py": 46.0,
    "check_composer_paste.py": 6.0,
    "check_drop_upload.py": 6.0,  # PR-2.7; estimated until the next refresh
    # PR-3.5; not yet timed on CI: about 12 s on a dev box under the
    # headless shell (one app, a second link, the size passed four times).
    "check_two_clients.py": 12.0,
    # PR-3.6; not yet timed on CI: about 40 s on a dev box under the
    # headless shell (one app, two sessions, the service stopped and started
    # again under them, the window's reconnect and the sandbox's re-hold).
    "check_service_restart.py": 41.0,
    "check_service_restart_tabs.py": 25.0,  # measured locally
    "check_composer_spell_click.py": 5.9,
    "check_token_use_prefs.py": 5.3,
    "check_auto_delete.py": 5.2,
    "check_clone_repo.py": 5.2,
    "check_composer_draft.py": 4.5,
    # Not yet timed on CI since the stack's actions were added to it: 23 s
    # on a dev box under the headless shell (one app, some forty landings,
    # six merges asked and answered by the service's stub).
    "check_pr_stack_rail.py": 29.0,
    "check_icon_dialog_none.py": 3.8,
    "check_panel_resize_save.py": 3.8,
    "check_pr_page_focus.py": 3.2,
    "check_pr_page_patch.py": 3.1,
    "check_project_row_click.py": 3.1,
    "check_status_icon.py": 3.1,
    "check_root_name_links.py": 2.9,
    "check_panel_bg_tab_width.py": 1.9,
    "check_notify_badge.py": 1.2,
    "check_editor_narrow.py": 1.1,
    # Not yet timed on CI: about 5 s on a dev box under the headless shell
    # (a service of its own, a dozen round trips and four debounces).
    "check_editor_save.py": 5.0,
    "check_editor_preview.py": 5.0,  # not yet timed on CI
    # Not yet timed on CI: about 6 s on a dev box under the headless shell
    # (a service of its own, the listings, the walk and a few debounces).
    "check_filetree.py": 6.0,
    # Not yet timed on CI: about 5 s on a dev box under the headless shell
    # (a service of its own, two renames, three pastes, the clipboard reads).
    "check_filetree_ops.py": 5.0,
    # Not yet timed on CI: about 9 s on a dev box under the headless shell
    # (an app and a service of its own, three tabs, one spawn, a panel shell).
    "check_local_extras.py": 9.0,
    "check_path_picker.py": 8.0,  # PR-3.2: a local run, until a CI run refreshes it
    # 14.3 s on CI (PR 664) before the 8 s held launch was added.
    "check_open_in_browser.py": 22.0,
    # Skips in CI's container (no user namespace for bubblewrap), so its
    # weight is what a skip costs; a machine that can build a box spends
    # about as long on the boxes and the live grant. (The refresh script
    # rewrites the table and drops this: put it back by hand.)
    "check_sandbox_launch.py": 1.0,
    "check_panel_layout.py": 78.0,  # measured locally
    "check_composer_spelling_optional.py": 0.5,
    "check_tab_drag.py": 0.5,
}
# A check the table doesn't know: about the median, so a new check neither
# vanishes into the busiest shard nor tips the lightest one over.
DEFAULT_SECONDS = 6.0


def check_seconds(path):
    return CHECK_SECONDS.get(os.path.basename(path), DEFAULT_SECONDS)


def shard(paths, index, count):
    """The paths that shard `index` (1-based) of `count` runs, in the
    order discover() gave them.

    Longest-processing-time-first: walk the checks heaviest first and hand
    each to the shard with the least time so far. Equal weights go by
    name and ties between shards go to the lower number, so every runner
    computes the same deal from the same set of files — a shard never
    needs to know what the others were given.
    """
    if not 1 <= index <= count:
        raise ValueError(f"shard {index}/{count} is out of range")
    loads = [0.0] * count
    mine = set()
    heaviest_first = sorted(
        paths, key=lambda p: (-check_seconds(p), os.path.basename(p)))
    for path in heaviest_first:
        lightest = loads.index(min(loads))
        loads[lightest] += check_seconds(path)
        if lightest == index - 1:
            mine.add(path)
    return [p for p in paths if p in mine]


def parse_shard(text):
    try:
        index, count = (int(part) for part in text.split("/"))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected I/N, e.g. 2/5, got {text!r}") from None
    if count < 1 or not 1 <= index <= count:
        raise argparse.ArgumentTypeError(f"shard {text} is out of range")
    return index, count


def discover(only):
    paths = sorted(glob.glob(os.path.join(SCRIPTS_DIR, "check_*.py")))
    if only:
        paths = [p for p in paths if any(s in os.path.basename(p) for s in only)]
    return paths


# A check that exits with this says it could not run here and did not fail:
# the autotools convention. check_sandbox_launch.py uses it where the machine
# can't give bubblewrap a user namespace (a CI container may not). A skip is
# never retried and never fails the run, but it is printed as what it is
# rather than counted as a pass.
SKIP_EXIT = 77


def no_portals(env):
    """Keep a check's GTK (`GDK_DEBUG`) and its libadwaita (the other) from
    asking the desktop's portals as they start: each question to one that does
    not answer blocks for 25 s, and a check has a deadline of its own. The
    headless wrapper does the same, and says more."""
    env["ADW_DISABLE_PORTAL"] = "1"
    env["GDK_DEBUG"] = ",".join(filter(None, [env.get("GDK_DEBUG"), "no-portals"]))


def run_check(path, timeout, use_dbus, env=None):
    """Run one check script; return (status, seconds) where status is
    'pass', 'skip', 'fail', or 'timeout'."""
    cmd = [sys.executable, path]
    if use_dbus:
        cmd = ["dbus-run-session", "--"] + cmd
    start = time.monotonic()
    # The checks reach past the protocol through the debug.* requests, which
    # the service serves only with this in its environment (D27); every
    # check sets it too, since the service is in-process.
    env = {**(env if env is not None else os.environ), "COLLINS_DEBUG_API": "1"}
    no_portals(env)
    # A check stages its own sessions (COLLINS_PROJECTS_DIR), and few of
    # them move the uploads: a scratch directory per check (per attempt,
    # a retry included), so no check's service reads or sweeps the user's
    # real ~/.local/share/collins/uploads and no check sees another's
    # uploads. (The service refuses that sweep on its own,
    # `uploads.sweep_refusal`; this keeps a check's uploads out of the real
    # directory as well.) A COLLINS_UPLOADS_DIR the environment names is
    # the parent, not the directory: the headless wrapper sets one for the
    # whole run, and the checks that count their pending uploads
    # (check_composer_paste.py, check_drop_upload.py) found each other's
    # pastes in it. A check that sets its own in its preamble wins, the
    # service being in-process.
    parent = env.get("COLLINS_UPLOADS_DIR") or None
    if parent:
        os.makedirs(parent, exist_ok=True)
    uploads_scratch = tempfile.mkdtemp(prefix="collins-e2e-uploads-", dir=parent)
    env["COLLINS_UPLOADS_DIR"] = uploads_scratch
    try:
        return _run_check(cmd, timeout, env, start)
    finally:
        shutil.rmtree(uploads_scratch, ignore_errors=True)


def _run_check(cmd, timeout, env, start):
    # A check spawns real children (VTEs, shims); its own process group lets
    # a timeout take the whole tree down rather than orphaning them.
    # And a SIGHUP that ends a process, or everything a check starts under a
    # `nohup` of this runner is deaf to one (e2e_service._child_of_the_check);
    # in its own session a check hears of no terminal closing.
    mark = uuid.uuid4().hex
    proc = subprocess.Popen(
        cmd, start_new_session=True, env={**env, MARK: mark},
        preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL),
    )  # fmt: skip
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout", time.monotonic() - start
    finally:
        if proc.poll() is None:  # the timeout, or a Ctrl+C here
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        end_leftovers(mark)
    if code == SKIP_EXIT:
        return "skip", time.monotonic() - start
    return ("pass" if code == 0 else "fail"), time.monotonic() - start


# Set to a value of its own in the environment of each check's run, which
# every process the run starts inherits: whose a process is, whatever became
# of its parents, and never somebody else's.
MARK = "COLLINS_E2E_RUN"
# How long what a check started has to go by itself. A check that was killed
# leaves its service and its keeper a SIGTERM, and a keeper gives what it
# holds 3 s before it kills it.
LEFTOVER_WAIT_S = 8.0


def marked(mark):
    """{pid: command line} of the living processes of the run *mark*. The
    mark is read from `/proc/<pid>/environ`, the environment as it was at the
    process's exec: one started with a scrubbed environment (`env -i`, bwrap's
    `--clearenv`) carries none and is missed, and so is what it starts. This
    is the backstop, not what ends a check's processes."""
    entry = f"{MARK}={mark}".encode()
    found = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                if entry not in fh.read().split(b"\0"):
                    continue
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                found[int(pid)] = fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        except OSError:
            continue  # gone meanwhile, a zombie, or another user's
    return found


def end_leftovers(mark, wait_s=None):
    """End what a check's run left running, once it had its time to go, and
    say what it was: a check ends what it starts, so each line printed here is
    a fault of the check's, of `e2e_service`'s or of the service's."""
    deadline = time.monotonic() + (LEFTOVER_WAIT_S if wait_s is None else wait_s)
    while (left := marked(mark)) and time.monotonic() < deadline:
        time.sleep(0.1)
    for pid, command in left.items():
        print(f"=== left running, ended: {pid} {command[:160]} ===", flush=True)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    return left


def write_github_summary(results, shard_spec=None):
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    icons = {"pass": "✅", "flaky": "⚠️", "skip": "⏭️", "fail": "❌", "timeout": "⏰"}
    with open(summary_path, "a", encoding="utf-8") as f:
        title = "## E2E checks"
        if shard_spec:
            title += f" (shard {shard_spec[0]}/{shard_spec[1]})"
        f.write(f"{title}\n\n")
        f.write("| Check | Result | Time |\n|---|---|---|\n")
        for name, status, secs in results:
            f.write(f"| `{name}` | {icons[status]} {status} | {secs:.1f}s |\n")
        f.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", action="append", default=[], metavar="SUBSTR")
    parser.add_argument("--shard", type=parse_shard, default=None, metavar="I/N")
    parser.add_argument("--timeout", type=int, default=300, metavar="SECS")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    # So that a SIGTERM too runs what `_run_check` does on the way out.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))

    checks = discover(args.only)
    if args.shard:
        checks = shard(checks, *args.shard)
    if not checks:
        print("run_e2e: no checks matched", file=sys.stderr)
        return 2
    if args.list:
        for path in checks:
            print(f"{check_seconds(path):6.1f}s  {os.path.basename(path)}")
        print(f"{sum(map(check_seconds, checks)):6.1f}s  total (estimated)")
        return 0

    use_dbus = shutil.which("dbus-run-session") is not None
    if not use_dbus:
        print(
            "run_e2e: dbus-run-session not found; checks share the ambient "
            "session bus",
            file=sys.stderr,
        )

    env = None
    results = []
    for i, path in enumerate(checks, 1):
        name = os.path.basename(path)
        print(f"\n=== [{i}/{len(checks)}] {name} ===", flush=True)
        status, secs = run_check(path, args.timeout, use_dbus, env)
        if status not in ("pass", "skip"):
            print(f"=== {name}: {status.upper()} ({secs:.1f}s), retrying ===",
                  flush=True)
            status2, secs2 = run_check(path, args.timeout, use_dbus, env)
            secs += secs2
            status = "flaky" if status2 == "pass" else status2
        print(f"=== {name}: {status.upper()} ({secs:.1f}s) ===", flush=True)
        results.append((name, status, secs))

    print("\n=== e2e summary ===")
    for name, status, secs in results:
        print(f"  {status.upper():7}  {secs:6.1f}s  {name}")
    failed = [r for r in results if r[1] not in ("pass", "flaky", "skip")]
    skipped = [r for r in results if r[1] == "skip"]
    total = sum(secs for _, _, secs in results)
    tail = f", {len(skipped)} skipped" if skipped else ""
    ran = len(results) - len(failed) - len(skipped)
    print(f"  {ran}/{len(results)} passed{tail} in {total:.1f}s")
    write_github_summary(results, args.shard)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
