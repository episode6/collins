# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-25. Full change history: git log for this file.

import errno
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

# Namespaces the unit-test suite must not reach. The suite runs on
# `python3-gi` alone — GLib/GObject/Gio, none of the GTK stack — because
# constructing widgets needs a display on top, and that is the e2e job's
# business (scripts/run_e2e.py). The CI image (.github/docker/ci.Dockerfile)
# carries the whole stack for e2e's sake, so absence of packages no longer
# enforces the rule on CI; this finder does, there and on dev machines alike,
# so a test importing a GTK-dependent module fails the same way everywhere.
_CI_MISSING_NAMESPACES = frozenset({"Adw", "Gdk", "Graphene", "Gsk", "Gtk", "Vte"})


class _BlockNamespacesMissingOnCI:
    """Meta-path finder that refuses the GTK-stack `gi.repository` namespaces.

    Sits ahead of PyGObject's importer so it catches both import styles — a
    `gi.require_version()` call and a bare `from gi.repository import Gtk`
    (which `collins.usagepanel` does), the latter being why patching
    `require_version` alone would not be enough.
    """

    def find_spec(self, fullname, path=None, target=None):
        prefix = "gi.repository."
        if fullname.startswith(prefix):
            namespace = fullname[len(prefix):]
            if namespace in _CI_MISSING_NAMESPACES:
                raise ImportError(
                    f"gi.repository.{namespace} is deliberately unavailable to the test "
                    f"suite: unit tests run on python3-gi alone, without the GTK stack or "
                    f"a display, and this finder enforces that (see tests/conftest.py).\n"
                    f"Move the logic under test into a module that doesn't need the GTK "
                    f"stack — bgstatus, sessions, state, store and providers are all "
                    f"importable — or, to test widgets for real, write an e2e check "
                    f"(scripts/run_e2e.py), which has the full stack and Xvfb."
                )
        return None


def pytest_configure(config):
    sys.meta_path.insert(0, _BlockNamespacesMissingOnCI())


def make_transcript_lines(cwd: str, user_text: str, model: str = "claude-opus-4-8") -> list[dict]:
    """Minimal but realistic Claude Code transcript entries."""
    session_id = str(uuid.uuid4())
    return [
        {"type": "mode", "sessionId": session_id},
        {"type": "file-history-snapshot"},
        {
            "type": "user",
            "cwd": cwd,
            "sessionId": session_id,
            "timestamp": "2026-06-01T10:00:00.000Z",
            "message": {"role": "user", "content": user_text},
        },
        {
            "type": "assistant",
            "cwd": cwd,
            "sessionId": session_id,
            "timestamp": "2026-06-01T10:00:05.000Z",
            "message": {
                "role": "assistant",
                "model": model,
                "content": [
                    {"type": "text", "text": "Hello!"},
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}},
                ],
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "cache_read_input_tokens": 2000,
                },
            },
        },
        {
            "type": "user",
            "cwd": cwd,
            "sessionId": session_id,
            "timestamp": "2026-06-01T10:01:00.000Z",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}],
            },
        },
    ]


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    """A fake ~/.claude/projects with two projects and three sessions."""
    root = tmp_path / "projects"

    def write_session(project: str, cwd: str, user_text: str) -> str:
        project_dir = root / project
        project_dir.mkdir(parents=True, exist_ok=True)
        session_id = str(uuid.uuid4())
        path = project_dir / f"{session_id}.jsonl"
        lines = make_transcript_lines(cwd, user_text)
        path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
        return session_id

    ids = {
        "alpha1": write_session("-home-user-alpha", "/home/user/alpha", "Build the alpha feature"),
        "alpha2": write_session("-home-user-alpha", "/home/user/alpha", "Fix the alpha bug"),
        "beta1": write_session("-home-user-beta", "/home/user/beta", "Write beta docs"),
    }
    # noise that must be ignored
    (root / "-home-user-alpha" / "not-a-session.jsonl").write_text("{}", encoding="utf-8")
    (root / "-home-user-alpha" / f"{uuid.uuid4()}.jsonl").write_text("", encoding="utf-8")

    import collins.providers as providers_mod
    import collins.sessions as sessions_mod

    monkeypatch.setattr(sessions_mod, "CLAUDE_PROJECTS_DIR", root)
    # Force Claude available regardless of PATH.
    monkeypatch.setattr(providers_mod.ClaudeProvider, "available", lambda self: True)
    return root, ids


@pytest.fixture
def app_state(tmp_path, monkeypatch):
    """AppState isolated to a temp config dir."""
    import collins.panelhistory as panelhistory_mod
    import collins.state as state_mod

    config_dir = tmp_path / "config"
    old_dir = tmp_path / "old_config"  # isolated; pre-rebrand location
    older_dir = tmp_path / "older_config"  # isolated; oldest pre-rebrand location
    monkeypatch.setattr(state_mod, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(state_mod, "_OLD_CONFIG_DIRS", [old_dir, older_dir])
    monkeypatch.setattr(state_mod, "_STATE_FILE", config_dir / "state.json")
    monkeypatch.setattr(state_mod, "_LEGACY_NAMES_FILE", older_dir / "names.json")
    # The panel_states migration counts shell history files; keep it off
    # the real user's state dir.
    monkeypatch.setattr(panelhistory_mod, "_HISTORY_DIR", tmp_path / "panel_history")
    return state_mod


@pytest.fixture(autouse=True)
def _ask_no_real_cli_for_its_help(monkeypatch, tmp_path_factory):
    """A fresh launch asks its `claude` for `--help` (ClaudeProvider.
    supports_session_id). Only one a test staged under pytest's own temporary
    directory is ever run: a dev box's own reads as a CLI that takes no
    session id, so the suite says the same there as on CI, which has none."""
    import collins.providers as providers_mod

    ask = providers_mod._help_lists_session_id
    staged = os.path.realpath(tmp_path_factory.getbasetemp()) + os.sep
    monkeypatch.setattr(
        providers_mod,
        "_help_lists_session_id",
        lambda cli: os.path.realpath(cli).startswith(staged) and ask(cli),
    )


@pytest.fixture
def short_runtime(monkeypatch):
    """An `XDG_RUNTIME_DIR` of the test's own, with a short path and removed
    with it: for a test that binds a socket where the product would. One under
    `tmp_path` is short enough or not by where pytest's base directory is, and
    when it is not the product goes to its stand-in, which is no part of
    `tmp_path` (`_nothing_left_in_the_stand_in`)."""
    directory = tempfile.mkdtemp(prefix="cr-")
    monkeypatch.setenv("XDG_RUNTIME_DIR", directory)
    yield Path(directory)
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture(autouse=True)
def _nothing_left_in_the_stand_in(monkeypatch):
    """No test leaves a file in the runtime directory's stand-in.

    A runtime directory too long for a socket is replaced by
    `<tmp>/collins-<uid>/<hash of its path>` (`api.server._short_runtime_dir`):
    outside pytest's base directory, so nothing clears it, and the same place
    again for a run at the same base directory. Eight tests of
    `test_service_main.py` left their sockets there, and the next run found
    them ("Address already in use", 'stale' where 'none' was meant). What a
    test made there is removed with it, and a file in it is that test's
    error: it wants `short_runtime`."""
    try:
        from collins.api import server as api_server
    except (ImportError, ValueError):  # no gi, or no libsoup typelib
        yield  # nothing here can bind a socket: only the tests that need it fail
        return

    short, made = api_server._short_runtime_dir, set()

    def noted(intended):
        directory = short(intended)
        if not os.path.lexists(directory):
            made.add(directory)
        return directory

    monkeypatch.setattr(api_server, "_short_runtime_dir", noted)
    yield
    left = [os.path.join(d, name) for d in made if os.path.isdir(d) for name in os.listdir(d)]
    for directory in made:
        shutil.rmtree(directory, ignore_errors=True)
    assert not left, f"left outside pytest's directory, for the next run to find: {left}"


@pytest.fixture(autouse=True)
def _run_no_real_cli_command(monkeypatch, tmp_path_factory):
    """`providers.run_cli` is the one road to the CLI's own commands (`agents`,
    `stop`): only a CLI staged under pytest's temporary directory is ever run,
    or a `subprocess.run` the test replaced itself. A dev box has a real one,
    with real agents on its list."""
    import subprocess

    import collins.providers as providers_mod

    run, real = providers_mod.run_cli, subprocess.run
    staged = os.path.realpath(tmp_path_factory.getbasetemp()) + os.sep

    def guarded(argv, timeout):
        if subprocess.run is real and not os.path.realpath(argv[0]).startswith(staged):
            raise OSError(f"the unit suite runs no real CLI: {argv}")
        return run(argv, timeout)

    monkeypatch.setattr(providers_mod, "run_cli", guarded)


# Where this run's staged CLIs are, once pytest has said (`_staged_clis_are_here`).
_STAGED: list[str] = []


def _start_no_real_cli(event, args):
    """No `claude` and no `gh` but one staged under pytest's temporary directory
    is started by this process or by a child it forks. A `SessionStore` over
    sessions with no name asks for their titles, and a service core at each
    subscribe whether `gh` is signed in, on a thread, with the program it finds:
    on a dev box that was the real one, on the user's login. CI has neither, and
    a start refused here fails as it does there: no such file.

    An audit hook and no fixture, since the thread can outlive its test: one
    holds from here to the end of the process, between two tests and after the
    last, over `Popen`, `posix_spawn` and every `exec`, a forked pty child's
    included. What a *shell* starts is not this process's: a test that types a
    command into one has a staged CLI first on its PATH, and a service of its own
    a scratch HOME, whose profile cannot put another before it (`LiveService`)."""
    if event == "subprocess.Popen":
        program, env = args[0], args[3]
    elif event in ("os.exec", "os.posix_spawn"):
        program, env = args[0], args[2]
    else:
        return
    if not isinstance(program, str | bytes | os.PathLike):
        return
    program = os.fsdecode(program)
    if os.sep not in program:
        # Not always the PATH the start itself uses: with none in `env` that is
        # the system's default one, and an `env` of bytes is not read here. Only
        # the file found can differ: a `claude` or `gh` that is not a staged one
        # is refused by its name wherever it was looked for.
        program = shutil.which(program, path=(env or os.environ).get("PATH")) or program
    real = os.path.realpath(program)
    if os.path.basename(program) not in ("claude", "gh") and "/claude/versions/" not in real:
        return
    if not any(real.startswith(directory) for directory in _STAGED):
        raise FileNotFoundError(errno.ENOENT, "the unit suite starts no real CLI", program)


sys.addaudithook(_start_no_real_cli)


@pytest.fixture(autouse=True, scope="session")
def _staged_clis_are_here(tmp_path_factory):
    _STAGED.append(os.path.realpath(tmp_path_factory.getbasetemp()) + os.sep)


@pytest.fixture(autouse=True)
def _drop_pr_status_listeners():
    """prstatus's listener registry is module-global, and every PrStore —
    including the one inside every SessionStore a test builds — registers
    into it. Cleared after each test, or stores built by one test would keep
    hearing about fetches made by another."""
    yield
    import collins.prstatus as prstatus_mod

    prstatus_mod._listeners.clear()
