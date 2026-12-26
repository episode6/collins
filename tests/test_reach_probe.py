# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Whether this machine can launch a session able to route to a client's
network (`reach.probe`), on fake runs: each verdict and its words, how the
tools are found, which of pasta's options a launch is given, and who waits
for the answer. The launch itself, and `reachrun.py --probe`, are
tests/test_reachrun.py's; the real machine is scripts/check_reach_launch.py's."""

import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from collins import reachrun
from collins.service import reach

# `pasta --help` as Ubuntu 26.04 has it (0.0~git20260120), cut to what is
# around the options asked for.
HELP_RESOLUTE = """\
Usage: pasta [OPTION]... [COMMAND] [ARGS]...

  -d, --debug\t\tBe verbose
  -q, --quiet\t\tDon't print informational messages
  -f, --foreground\tDon't run in background
  --freebind\t\tBind to any address for forwarding
  --no-map-gw\t\tDon't map gateway address to host
  -4, --ipv4-only\tEnable IPv4 operation only
  --host-lo-to-ns-lo\tTranslate host-loopback forwards to
\t\t\tnamespace loopback
  --userns NSPATH \tTarget user namespace to join
  --config-net\t\tConfigure tap interface in namespace
  --no-copy-routes\tDEPRECATED:
"""
# And as 24.04 has it (0.0~git20240220): no --host-lo-to-ns-lo.
HELP_NOBLE = """\
Usage: pasta [OPTION]... [COMMAND] [ARGS]...

  -d, --debug\t\tBe verbose
  -q, --quiet\t\tDon't print informational messages
  -e, --stderr\t\tLog to stderr too
  --no-ra\t\tDisable router advertisements
  --no-map-gw\t\tDon't map gateway address to host
  --no-netns-quit\tDon't quit if filesystem-bound target
  \t\t\tnetwork namespace is deleted
  --config-net\t\tConfigure tap interface in namespace
  --no-copy-routes\tDEPRECATED:
"""


def test_the_options_of_two_pastas():
    assert reach.pasta_flags(HELP_RESOLUTE) == [
        "--config-net", "--quiet", "--no-map-gw", "--host-lo-to-ns-lo",
    ]
    assert reach.pasta_flags(HELP_NOBLE) == ["--config-net", "--quiet", "--no-map-gw"]


def test_an_option_another_ones_words_mention_is_not_one():
    mentioned = "  --config-net\n  --splice-only\t\tImplies --no-map-gw and --quiet\n"
    assert reach.pasta_flags(mentioned) == ["--config-net"]
    assert reach.pasta_flags("  --config-net\n  --quiet-please\n  --no-map-gw=no\n") == ["--config-net"]


@pytest.mark.parametrize("text", ["", "  -q, --quiet\t\tDon't print\n", "see --config-net\n"])
def test_a_pasta_that_cannot_set_up_a_namespace_has_no_options(text):
    assert reach.pasta_flags(text) is None


# ---- the verdict ------------------------------------------------------------


@pytest.fixture
def machine(tmp_path):
    """The four tools as files in a directory, and its environment."""
    for name in reach.TOOLS:
        path = tmp_path / name
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
    return tmp_path, {"PATH": str(tmp_path), "HOME": "/home/x"}


class Runs:
    """`subprocess.run`, answering `pasta --help` and the rehearsal."""

    def __init__(self, help_text=HELP_RESOLUTE, status=0, stderr="", on_help=None, on_probe=None):
        self.asked = []
        self._help, self._status, self._stderr = help_text, status, stderr
        self._on_help, self._on_probe = on_help, on_probe

    def __call__(self, argv, **kwargs):
        self.asked.append((argv, kwargs))
        asking_help = argv[1:] == ["--help"]
        failure = self._on_help if asking_help else self._on_probe
        if failure is not None:
            raise failure
        if asking_help:
            # pasta prints it to stdout and exits 1; which, is nothing to rest on.
            return SimpleNamespace(returncode=1, stdout="", stderr=self._help)
        return SimpleNamespace(returncode=self._status, stdout="", stderr=self._stderr)


def test_a_machine_that_can(machine):
    where, env = machine
    runs = Runs()
    probed = reach.probe(env, run=runs)
    assert probed.available and probed.verdict == "available"
    assert probed.tools == {name: str(where / name) for name in reach.TOOLS}
    assert probed.flags == tuple(reachrun.PASTA_FLAGS)
    (help_argv, help_how), (argv, how) = runs.asked
    assert help_argv == [str(where / "pasta"), "--help"] and help_how["timeout"] == 3
    assert argv == [
        sys.executable, reachrun.__file__, "--probe",
        *(str(where / name) for name in ("pasta", "nft", "nsenter", "unshare")),
        "--", *reachrun.PASTA_FLAGS,
    ]  # fmt: skip
    assert how["timeout"] == 8 and how["env"] == env and how["stdin"] == subprocess.DEVNULL
    assert probed.described() == (
        f"pasta {where}/pasta [--config-net --quiet --no-map-gw --host-lo-to-ns-lo]; nft {where}/nft"
    )


def test_an_older_pasta_is_given_what_it_knows(machine):
    _where, env = machine
    runs = Runs(HELP_NOBLE)
    probed = reach.probe(env, run=runs)
    assert probed.available and probed.flags == ("--config-net", "--quiet", "--no-map-gw")
    assert runs.asked[1][0][-3:] == ["--config-net", "--quiet", "--no-map-gw"]


@pytest.mark.parametrize("name", reach.TOOLS)
def test_a_tool_that_is_missing_is_named(machine, monkeypatch, name):
    where, env = machine
    monkeypatch.setattr(reach, "_SYSTEM_DIRS", ())
    (where / name).unlink()
    runs = Runs()
    probed = reach.probe(env, run=runs)
    assert probed.verdict == f"{name} is not installed" and not probed.available
    assert runs.asked == []
    # The others are still told, for `--check`.
    assert set(probed.tools) == set(reach.TOOLS) - {name}


def test_a_tool_off_the_path_is_found_where_the_system_keeps_it(machine, monkeypatch, tmp_path):
    where, env = machine
    system = tmp_path / "sbin"
    system.mkdir()
    (where / "nft").rename(system / "nft")
    monkeypatch.setattr(reach, "_SYSTEM_DIRS", (str(system),))
    assert reach.find_tool("nft", env) == str(system / "nft")
    # The PATH goes first, and an entry of it that is no absolute path (the
    # service's own directory, whatever that is) not at all.
    monkeypatch.chdir(where)
    assert reach.find_tool("pasta", {"PATH": f".::{where}"}) == str(where / "pasta")
    assert reach.find_tool("pasta", {"PATH": "."}) is None


@pytest.mark.parametrize(("name", "variable"), [("pasta", "COLLINS_PASTA"), ("nft", "COLLINS_NFT")])
def test_an_override_is_the_tool_or_none(machine, tmp_path, name, variable):
    where, env = machine
    other = tmp_path / "other"
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    assert reach.find_tool(name, {**env, variable: str(other)}) == str(other)
    for gone in (str(tmp_path / "nowhere"), "other"):
        assert reach.probe({**env, variable: gone}, run=Runs()).verdict == f"{name} is not installed"
    assert reach.find_tool(name, {**env, variable: ""}) == str(where / name)


def test_a_pasta_that_cannot_configure_a_namespace(machine):
    where, env = machine
    runs = Runs("  -q, --quiet\n")
    probed = reach.probe(env, run=runs)
    assert probed.verdict == "this pasta cannot configure a namespace (no --config-net)"
    assert len(runs.asked) == 1
    assert probed.described() == f"pasta {where}/pasta; nft {where}/nft"


@pytest.mark.parametrize(
    ("runs", "why"),
    [
        (
            Runs(status=1, stderr="Couldn't configure user mappings\nclone: Operation not permitted\n"),
            "clone: Operation not permitted",
        ),
        (Runs(status=1), "no reason given"),
        (Runs(status=-9, stderr="x" * 500), "x" * 200),
        (Runs(status=1, stderr="a \x1b[31mred\x07 word"), "a  [31mred  word"),
        (Runs(on_probe=subprocess.TimeoutExpired("x", 8)), "no answer within 8 s"),
        (Runs(on_probe=PermissionError(13, "Not permitted")), "PermissionError: [Errno 13] Not permitted"),
        (Runs(on_help=subprocess.TimeoutExpired("x", 3)), "pasta --help: TimeoutExpired"),
        (Runs(on_help=OSError(8, "Exec format error")), "pasta --help: OSError"),
    ],
)
def test_a_machine_that_refuses_says_why(machine, runs, why):
    _where, env = machine
    probed = reach.probe(env, run=runs)
    assert probed.verdict == f"this machine does not allow it: {why}"
    assert not probed.available


# ---- asked once, on a thread --------------------------------------------------


def test_the_machine_is_asked_once_and_the_answer_kept(caplog):
    caplog.set_level("INFO")
    asked = []

    def run(env):
        asked.append((env, threading.current_thread() is threading.main_thread()))
        return reach.Probed("available")

    env = {"PATH": "/bin"}
    machine = reach.MachineProbe(env, run)
    assert machine.answer().available and machine.answer().available
    assert asked == [(env, False)]
    assert "client network: available" in caplog.text


def test_whoever_asks_early_waits_for_the_answer_but_not_for_long(monkeypatch):
    go = threading.Event()

    def run(_env):
        go.wait(10)
        return reach.Probed("available")

    monkeypatch.setattr(reach, "PROBE_WAIT_S", 0.1)
    machine = reach.MachineProbe({}, run)
    assert machine.answer().verdict == reach.NOT_ASKED
    # The wait is one, however many ask: the bound counts from the start.
    began = time.monotonic()
    for _ in range(50):
        assert not machine.answer().available
    assert time.monotonic() - began < 0.1
    go.set()
    assert machine._landed.wait(5)
    assert machine.answer().available


def test_a_probe_that_breaks_is_a_machine_that_cannot(caplog):
    def run(_env):
        raise RuntimeError("broken")

    probed = reach.MachineProbe({}, run).answer()
    assert probed.verdict == "this machine does not allow it: RuntimeError"
    assert "asking the machine failed" in caplog.text
