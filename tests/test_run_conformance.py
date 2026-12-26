"""scripts/run_conformance.py: what the kit is told a Collins service must
list. Without it a service that stopped listing `reach-exec` would have every
command check of the kit skipped, and the CI job would stay green."""

import importlib.util
import os

import pytest

_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "scripts", "run_conformance.py",
)
_spec = importlib.util.spec_from_file_location("run_conformance", _PATH)
run_conformance = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_conformance)


@pytest.mark.parametrize("release, listed", [
    ("5.15.0-91-generic", False),
    ("6.4.16", False),
    ("6.5.0", True),
    ("6.11.0-1018-azure", True),
    ("7.0.0-48-generic", True),
    ("10.1", True),
    ("no version", True),  # unreadable: fail loudly rather than skip quietly
])
def test_commands_are_required_from_linux_6_5_on(release, listed):
    caps = run_conformance.required_caps(release)
    assert "reach" in caps and "reach-shell" in caps and "shells-kept" in caps
    assert ("reach-exec" in caps) is listed


def test_the_service_gets_the_named_tools_and_nothing_else_of_this_shell(tmp_path, monkeypatch):
    """`COLLINS_PASTA=/nowhere` is how the kit's skips are seen on a machine
    that can launch a session able to route."""
    monkeypatch.setenv("COLLINS_PASTA", "/nowhere")
    monkeypatch.setenv("COLLINS_PROJECTS_DIR", "/a/persons/own")
    env = run_conformance.stage(str(tmp_path), "com.example.Test")
    assert env["COLLINS_PASTA"] == "/nowhere"
    assert "COLLINS_PROJECTS_DIR" not in env
    assert env["COLLINS_APP_ID"] == "com.example.Test"
