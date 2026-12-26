#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Run the conformance kit (conformance/) against this checkout's service.

The kit is a client of the published API and knows nothing of Collins; this
script is the Collins side of running it: a scratch tree, a service of this
checkout on it with no keeper (`COLLINS_KEEPER=none`, so the run's sessions
end with the service), the kit's fake claude installed as the `claude` the
service finds (`claude_cli_path` in the scratch `state.json`, and first on
the service's `PATH`), a scratch `HOME` so the fake's transcripts land in a
`~/.claude/projects` that is the service's, and then the kit itself as a
subprocess, with its exit status as this script's. It is what the
`conformance` CI job runs; on a dev machine:

    python3 scripts/run_conformance.py                     # every level and family the service lists
    python3 scripts/run_conformance.py --skip-family sandbox   # the CI job's shape, no bubblewrap
    COLLINS_PASTA=/nowhere python3 scripts/run_conformance.py  # no session able to route, as in CI
    python3 scripts/run_conformance.py --service-only      # start a service, print its socket, wait

Everything after the script's own options goes to the kit (`python3 -m
conformance --help`). The real `claude` is never started: the fake is the
only `claude` on the service's PATH, and the scratch state disables the
title and icon runs.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE = os.path.join(REPO, "conformance", "fake_claude.py")
# Of this shell's `COLLINS_*`, what the service still gets: its log level, and
# the two tools of a launch able to route (a path that does not exist makes the
# service say it cannot launch one, as it does in CI's container).
KEPT = ("COLLINS_LOG", "COLLINS_PASTA", "COLLINS_NFT")


def required_caps(release: str) -> list[str]:
    """What the hello of a Collins service must list on a machine whose
    kernel is *release*, so that a service that stops listing one fails this
    run instead of having its checks skipped. `shells-kept` is always
    listed, beside `shells`, and `reach-shell` beside `reach`: whether a shell
    can be started so is each spawn's answer. `reach-exec` needs Linux 6.5
    (docs/api/index.md). The kernel's own version is read and never the
    service's opinion of it (`reachserver.pins_callers`), which answering
    False on a kernel that can is the regression to catch; a version nobody
    can read counts as a new kernel."""
    match = re.match(r"(\d+)\.(\d+)", release)
    old = match is not None and (int(match[1]), int(match[2])) < (6, 5)
    always = ["shells-kept", "reach", "reach-shell"]
    return always if old else [*always, "reach-exec"]


def stage(root: str, app_id: str) -> dict:
    """The scratch tree and the service's environment."""
    home = os.path.join(root, "home")
    bin_dir = os.path.join(root, "bin")
    for path in (
        home,
        bin_dir,
        os.path.join(home, ".claude", "projects"),
        os.path.join(root, "config", "collins"),
    ):
        os.makedirs(path, exist_ok=True)
    claude = os.path.join(bin_dir, "claude")
    shutil.copy(FAKE, claude)
    os.chmod(claude, 0o755)
    with open(os.path.join(home, ".claude.json"), "w", encoding="utf-8") as handle:
        handle.write("{}\n")
    state = {
        "settings": {
            "welcome_seen": True,
            "gh_welcome_dismissed": True,
            "title_model": "none",
            "icon_model": "none",
            "auto_renew_login": False,
            "refresh_prs_on_launch": False,
            "claude_cli_path": bin_dir,
        }
    }
    with open(os.path.join(root, "config", "collins", "state.json"), "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    env = dict(os.environ)
    for name in list(env):
        if name.startswith("COLLINS_") and name not in KEPT:
            del env[name]
    # What the spawn environment table says the server sets: taken out, so the
    # kit sees the server's own setting and not this shell's (a run from inside
    # a Collins session inherits ConEmuANSI=ON and TERM_PROGRAM=kitty).
    for name in ("TERM", "COLORTERM", "VTE_VERSION", "ConEmuANSI", "TERM_PROGRAM"):
        env.pop(name, None)
    env.update(
        {
            "HOME": home,
            "COLLINS_APP_ID": app_id,
            "COLLINS_KEEPER": "none",
            "COLLINS_CHATS_DIR": os.path.join(home, ".local", "share", "collins", "chats"),
            "COLLINS_UPLOADS_DIR": os.path.join(root, "uploads"),
            "COLLINS_PTY_STATE_DIR": os.path.join(root, "pty"),
            "XDG_CONFIG_HOME": os.path.join(root, "config"),
            "XDG_STATE_HOME": os.path.join(root, "state"),
            "XDG_CACHE_HOME": os.path.join(root, "cache"),
            "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
            "PATH": bin_dir + os.pathsep + env.get("PATH", "/usr/bin:/bin"),
            "SHELL": env.get("SHELL") or "/bin/bash",
        }
    )
    return env


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--service-only", action="store_true", help="start the service, print the socket, wait"
    )
    parser.add_argument("--keep", action="store_true", help="leave the scratch tree behind")
    parser.add_argument("--root", default="", help="the scratch tree (default: a temporary directory)")
    own, kit_args = parser.parse_known_args(argv)
    root = own.root or tempfile.mkdtemp(prefix="cc-")  # short: a socket path is bounded at 107 bytes
    app_id = "com.episode6.Collins.Conf." + uuid.uuid4().hex[:6]
    env = stage(root, app_id)
    # The socket's place is computed from this process's environment and the
    # service's alike, so the two must agree: with no runtime directory (CI's
    # container has none) the service would fall back to a state directory
    # under its scratch HOME while this process looked under its own. A
    # runtime directory of the scratch tree's own, set here before the
    # harness is imported, keeps them together; the harness then makes its
    # short `cr-*` directory inside it and spawns the service with the
    # environment it is handed.
    if not os.environ.get("XDG_RUNTIME_DIR"):
        runtime = os.path.join(root, "run")
        os.makedirs(runtime, mode=0o700, exist_ok=True)
        os.environ["XDG_RUNTIME_DIR"] = runtime
    os.environ["COLLINS_APP_ID"] = app_id
    sys.path.insert(0, os.path.join(REPO, "scripts"))
    sys.path.insert(0, REPO)
    import e2e_service

    env["XDG_RUNTIME_DIR"] = os.environ["XDG_RUNTIME_DIR"]
    from collins.api import server as api_server

    e2e_service.start_service(env=env, app_id=app_id)
    sock = api_server.socket_path(app_id)
    print(f"service {app_id} on {sock}", flush=True)
    print(f"scratch tree {root}", flush=True)
    try:
        if own.service_only:
            print("waiting; Ctrl+C ends the service", flush=True)
            try:
                while True:
                    import time

                    time.sleep(3600)
            except KeyboardInterrupt:
                return 0
        kit_scratch = os.path.join(root, "kit")
        command = [
            sys.executable,
            "-m",
            "conformance",
            sock,
            "--fake-claude",
            FAKE,
            "--scratch",
            kit_scratch,
            "--collins-client",  # Collins puts it on every session's PATH: none there is a fail
            *(word for cap in required_caps(os.uname().release) for word in ("--require-cap", cap)),
            *kit_args,
        ]
        print(" ".join(command), flush=True)
        kit_env = dict(os.environ)
        return subprocess.call(command, cwd=REPO, env=kit_env)
    finally:
        e2e_service._stop_all()
        if not own.keep and not own.root:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
