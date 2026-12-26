# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The launcher of a session that can use a client's network
(collins.reachrun): what it will run, that whatever goes wrong before the
session starts it as a plain one, and how it waits for it. The tools are
stand-ins; scripts/check_reach_launch.py makes the real namespace."""

import ast
import contextlib
import errno
import functools
import json
import os
import resource
import signal
import subprocess
import sys
import textwrap
import time
import types

import pytest

from collins import reachfwd, reachrun

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALL = ["--config-net", "--quiet", "--no-map-gw", "--host-lo-to-ns-lo"]
NOBLE = ["--config-net", "--quiet", "--no-map-gw"]


def tool(path, body="exit 0\n"):
    path.write_text("#!/bin/sh\n" + textwrap.dedent(body))
    path.chmod(0o755)
    return str(path)


@pytest.fixture(autouse=True)
def this_processs_signals():
    """A plain launch puts the signals back at their default before it execs,
    and with a fake exec that is this process: with SIGPIPE at its default a
    later test that writes to a closed socket would end the whole run."""
    before = {signum: signal.getsignal(signum) for signum in reachrun._SIGNALS}
    yield
    for signum, handler in before.items():
        signal.signal(signum, handler)


@pytest.fixture
def config(tmp_path):
    """A config of tools that work: a pasta that starts what it is handed
    as its one child, an nft that takes everything, and a join that runs
    the command where it is."""
    doc = {
        "v": 1,
        "pasta": tool(
            tmp_path / "pasta",
            f"""\
            echo "$@" > {tmp_path}/pasta.args
            while [ "$1" != -- ]; do shift; done
            shift
            exec 3<&0
            "$@" <&3 3<&- &
            exec 3<&- 0</dev/null
            wait
            """,
        ),
        "pasta_flags": list(ALL),
        "nft": tool(tmp_path / "nft", "cat > /dev/null\n"),
        "nsenter": tool(
            tmp_path / "nsenter",
            f"""\
            echo "$@" >> {tmp_path}/nsenter.args
            while [ "$1" != -- ]; do shift; done
            shift
            exec "$@"
            """,
        ),
        "unshare": tool(tmp_path / "unshare", 'while [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n'),
        "socket": str(tmp_path / "reach.sock"),
        "pty": 12,
        "uid": 1000,
        "gid": 1001,
    }
    # (Descriptor 3, because a shell gives a job in the background /dev/null.)
    path = tmp_path / "config.json"

    class Config:
        file = str(path)

        def __init__(self):
            self.doc = doc

        def write(self, **changes):
            path.write_text(json.dumps({**doc, **changes}))
            return self.file

    out = Config()
    out.write()
    return out


# -- it is a script on its own


@pytest.mark.parametrize("module", [reachrun, reachfwd])
def test_stdlib_only(module):
    """Both run by their path, in whatever Python the service has, with no
    package around them. The one import that is no library's is the holder's
    of the file beside it."""
    with open(module.__file__, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative imports"
            imported.add(node.module.split(".")[0])
    if module is reachrun:
        assert "reachfwd" in imported
        imported.remove("reachfwd")
    assert imported <= set(sys.stdlib_module_names)


# -- the config


def test_a_good_config_is_read(config):
    assert reachrun.read_config(config.file) == config.doc
    assert reachrun.read_config(config.write(pasta_flags=NOBLE))["pasta_flags"] == NOBLE


BAD = [
    {"v": 2},
    {"v": True},
    {"v": None},
    {"pasta": "pasta"},
    {"pasta": "/does/not/exist"},
    {"pasta": "/"},
    {"pasta": "/etc/passwd"},
    {"nft": None},
    {"nsenter": 3},
    {"unshare": "/bin/sh\0x"},
    {"pasta_flags": "--config-net"},
    {"pasta_flags": []},
    {"pasta_flags": ["--quiet"]},
    {"pasta_flags": ["--config-net", "--config-net"]},
    {"pasta_flags": ["--config-net", "--debug"]},
    {"pasta_flags": ["--config-net", 3]},
    {"pasta_flags": None},
    {"socket": "reach.sock"},
    {"socket": None},
    {"pty": 0},
    {"pty": "12"},
    {"pty": True},
    {"uid": -1},
    {"gid": None},
]


@pytest.mark.parametrize("change", BAD, ids=str)
def test_a_bad_config_starts_the_session_plainly(config, change, capfd):
    ran = []
    config.write(**change)
    with pytest.raises(reachrun.Unavailable):
        reachrun.read_config(config.file)
    argv = [config.file, "--", "claude", "--resume", "x"]
    assert reachrun.main(argv, exec_fn=lambda *a: ran.append(a)) == 0
    assert ran == [("claude", ["claude", "--resume", "x"])]
    err = capfd.readouterr().err
    assert err.startswith("collins: client network unavailable (")
    assert err.endswith("); starting without it\n")
    assert err.count("\n") == 1


@pytest.mark.parametrize("text", [None, "", "{", "[1]", "3", "[" * 100000])
def test_a_config_that_is_none(tmp_path, text):
    path = tmp_path / "c.json"
    if text is not None:
        path.write_text(text)
    ran = []
    assert reachrun.main([str(path), "--", "claude"], exec_fn=lambda *a: ran.append(a)) == 0
    assert ran == [("claude", ["claude"])]


# -- what is run


@pytest.mark.parametrize("flags", [ALL, NOBLE])
def test_pasta_is_handed_the_configs_options(flags):
    argv = reachrun.pasta_argv("/usr/bin/pasta", flags, ["--holder", "/run/c.json"])
    assert argv == [
        "/usr/bin/pasta", *flags, "--",
        "/bin/sh", "-c", 'exec "$0" "$@"', sys.executable, os.path.abspath(reachrun.__file__),
        "--holder", "/run/c.json",
    ]  # fmt: skip


def test_the_join():
    assert reachrun.join_argv("/usr/bin/nsenter", "/usr/bin/unshare", 4242, 1000, 1001, ["claude", "-c"]) == [
        "/usr/bin/nsenter", "-U", "-n", "--preserve-credentials", "-t", "4242", "--",
        "/usr/bin/unshare", "-U", "--map-user=1000", "--map-group=1001", "--",
        "claude", "-c",
    ]  # fmt: skip


def test_the_command_line():
    assert reachrun.split_argv(["/c.json", "--", "claude", "--", "x"]) == ("/c.json", ["claude", "--", "x"])
    for bad in ([], ["/c.json"], ["/c.json", "--"], ["/c.json", "claude", "x"], ["--holder", "--", "x"]):
        assert reachrun.main(bad, exec_fn=None) == 2


# -- a launch, with stand-ins for the tools


def run(config, *command, **kwargs):
    """The launcher as the shell runs it."""
    return subprocess.run(
        [sys.executable, reachrun.__file__, config.file, "--", *command],
        capture_output=True, text=True, timeout=30, check=False, **kwargs,
    )  # fmt: skip


def strays(tmp_path):
    """Processes of this test still there."""
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit() and int(entry) != os.getpid():
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as fh:
                    if str(tmp_path).encode() in fh.read():
                        found.append(entry)
            except OSError:
                pass
    return found


def test_a_launch_joins_the_holder_and_hands_the_status_on(config, tmp_path):
    done = run(config, "sh", "-c", "echo in; echo err >&2; exit 7")
    assert (done.returncode, done.stdout, done.stderr) == (7, "in\n", "err\n")
    assert (tmp_path / "pasta.args").read_text().split()[:4] == ALL
    test, session = (tmp_path / "nsenter.args").read_text().splitlines()
    assert test.endswith("/bin/sh -c :") and session.endswith("exit 7")
    assert test.split()[:5] == ["-U", "-n", "--preserve-credentials", "-t", session.split()[4]]
    assert "--map-user=1000 --map-group=1001" in session
    assert not os.path.exists(config.file + ".err") and not strays(tmp_path)


SHOW = 'echo "$NET_ONE|$NET_TWO|$PATH"'


def test_the_session_starts_with_the_configs_variables(config, tmp_path):
    """Over a variable of the same name in the launcher's own environment,
    and the rest of that environment with them."""
    environ = {**os.environ, "NET_ONE": "the shell's", "KEPT": "yes"}
    config.write(env={"NET_ONE": "the list's", "NET_TWO": "two = 2", "PATH": "/mine:/usr/bin:/bin"})
    done = run(config, "sh", "-c", SHOW + '; echo "$KEPT"', env=environ)
    assert (done.stdout, done.stderr) == ("the list's|two = 2|/mine:/usr/bin:/bin\nyes\n", "")
    assert not strays(tmp_path)


def test_pasta_and_the_holder_have_none_of_them(config, tmp_path):
    """Nor the join tried first: the session alone. The holder reads the
    same file and keeps nothing of them."""
    seen = tmp_path / "seen"
    seen.mkdir()
    for name in ("pasta", "nsenter", "nft"):
        body = open(config.doc[name]).read().removeprefix("#!/bin/sh\n")
        tool(tmp_path / name, f'echo "$NET_ONE" >> {seen}/{name}\n' + body)
    config.write(env={"NET_ONE": "s3cret"})
    # The holder is pasta's child: what it was started with, while it runs.
    look = tmp_path / "look.py"
    look.write_text(textwrap.dedent(f"""\
        import os
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                line = open(f"/proc/{{pid}}/cmdline", "rb").read()
                if b"--holder" in line and {config.file!r}.encode() in line:
                    environ = open(f"/proc/{{pid}}/environ", "rb").read()
                    print("holder", b"s3cret" in environ, b"s3cret" in line)
            except OSError:
                pass
        """))
    done = run(config, sys.executable, str(look))
    lines = done.stdout.splitlines()
    assert lines and set(lines) == {"holder False False"}
    assert (seen / "pasta").read_text() == "\n" and set((seen / "nft").read_text()) == {"\n"}
    # The join, tried and then made: the second is the session.
    assert (seen / "nsenter").read_text() == "\ns3cret\n"
    assert "s3cret" not in (tmp_path / "pasta.args").read_text() + (tmp_path / "nsenter.args").read_text()


def test_the_forwarder_is_handed_no_variables(config, monkeypatch):
    config.write(env={"NET_ONE": "s3cret"})
    served = []
    monkeypatch.setattr(reachfwd, "serve", served.append)
    monkeypatch.setattr(reachrun, "_reachfwd", lambda: reachfwd)
    assert reachrun.hold(config.file) == 0
    assert served == [config.doc]


def test_a_launch_that_falls_back_has_none_of_them(config, tmp_path):
    config.write(env={"NET_ONE": "s3cret"}, nsenter=tool(tmp_path / "refused", "exit 1\n"))
    done = run(config, "sh", "-c", SHOW)
    assert done.stdout.startswith("||") and "s3cret" not in done.stderr
    assert "the namespace can't be joined" in done.stderr


BAD_ENV = {
    "no object": ["NET_ONE=s3cret"],
    "65 members": {f"NET_{n}": "s3cret" for n in range(65)},
    "a bad name": {"NET-ONE": "s3cret"},
    "an empty name": {"": "s3cret"},
    "a long name": {"N" * 257: "s3cret"},
    "a name of ours": {"COLLINS_X": "s3cret"},
    "a NUL": {"NET_ONE": "s3cret\0"},
    "half a character": {"NET_ONE": "s3cret\ud800"},
    "a value too long": {"NET_ONE": "s3cret" + "x" * 32768},
    "a value too long in bytes": {"NET_ONE": "\U0001f600" * 8193},
    "a value that is no string": {"NET_ONE": 3},
    "null": None,
}


@pytest.mark.parametrize("env", BAD_ENV.values(), ids=BAD_ENV)
def test_a_config_whose_variables_are_none_starts_the_session_plainly(config, tmp_path, env):
    config.write(env=env)
    done = run(config, "sh", "-c", SHOW + "; exit 5")
    assert done.returncode == 5 and done.stdout.startswith("||")
    why = "its configuration's variables can't be read"
    assert done.stderr == f"collins: client network unavailable ({why}); starting without it\n"
    assert not (tmp_path / "pasta.args").exists() and not strays(tmp_path)


def test_the_most_a_config_may_carry(config):
    env = {f"N{n:0255d}": "v" for n in range(63)} | {"NET_ONE": "x" * 32768}
    config.write(env=env)
    assert reachrun.read_config(config.file)["env"] == env
    assert run(config, "sh", "-c", 'echo "${#NET_ONE}"').stdout == "32768\n"


def test_variables_the_system_will_not_take_start_the_session_without_them(config, tmp_path):
    """Each within the config's bounds, and all of them past the system's for
    one program: the session joins without any."""
    config.write(env={f"NET_{n}": "s3cret" * 5000 for n in range(63)} | {"NET_ONE": "s3cret"})
    # What a program may be started with is a quarter of its stack's limit.
    _soft, hard = resource.getrlimit(resource.RLIMIT_STACK)
    small = functools.partial(resource.setrlimit, resource.RLIMIT_STACK, (4 << 20, hard))
    done = run(config, "sh", "-c", SHOW + '; echo "$NET_1"; exit 5', preexec_fn=small)
    assert done.returncode == 5 and done.stdout.startswith("||") and "s3cret" not in done.stdout
    assert done.stderr == (
        "collins: the client network's variables are more than the system takes; starting without them\n"
    )
    assert (tmp_path / "nsenter.args").exists()


def test_a_session_that_cannot_be_started_says_nothing_of_its_variables(monkeypatch, capfd):
    """Any other failure is the plain start's to report."""

    def execve(*_args):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(os, "execve", execve)
    monkeypatch.setattr(os, "execv", lambda _path, _argv: os._exit(9))
    space = types.SimpleNamespace(close_life=lambda: None)
    pid = reachrun.start_session(["/bin/true"], space, {"NET_ONE": "s3cret"})
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 9
    assert capfd.readouterr().err == ""


def test_a_death_by_a_signal_is_128_and_it(config):
    assert run(config, "sh", "-c", "kill -KILL $$").returncode == 137
    assert run(config, "sh", "-c", "kill -TERM $$").returncode == 143


def test_the_session_starts_with_the_signals_a_shell_gives_it(config):
    """Python ignores SIGPIPE for itself and this process ignores the
    terminal's signals: a session inherits neither, in the namespace or
    without it."""
    # (The Python that shows it ignores two for itself, the same in each.)
    show = "print(next(l for l in open('/proc/self/status') if l.startswith('SigIgn')).split()[1])"
    plain = subprocess.run(
        [sys.executable, "-c", show], capture_output=True, text=True, check=True, restore_signals=True
    )
    assert run(config, sys.executable, "-c", show).stdout == plain.stdout
    config.write(v=9)
    assert run(config, sys.executable, "-c", show).stdout == plain.stdout


FAILURES = {
    "nft refuses": ({"nft": "echo 'Error: Operation not permitted' >&2\ncat >/dev/null\nexit 1\n"},
                    "Error: Operation not permitted"),
    "pasta refuses": ({"pasta": "echo 'a word' >&2\necho \"clone: Operation not permitted\" >&2\nexit 1\n"},
                      "clone: Operation not permitted"),
    "pasta says nothing": ({"pasta": "exit 0\n"}, "pasta made no namespace"),
    "no status line": ({"pasta": "echo hello\nexec sleep 60\n"}, "pasta made no namespace"),
    "two children": ({"pasta": "sleep 60 & a=$!\nsleep 60 & b=$!\n"
                      "echo '{\"ready\":true}'\nread x\nkill $a $b\n"},
                     "pasta has 2 children, not one"),
    "the join is refused": ({"nsenter": "exit 1\n"}, "the namespace can't be joined"),
    "control characters": ({"pasta": "printf 'bad \\033[31mword\\n' >&2\nexit 1\n"}, "bad  [31mword"),
}  # fmt: skip


@pytest.mark.parametrize("name", FAILURES)
def test_whatever_fails_the_session_starts_without_it(config, tmp_path, name):
    changes, why = FAILURES[name]
    config.write(**{key: tool(tmp_path / f"bad-{key}", body) for key, body in changes.items()})
    done = run(config, "sh", "-c", "echo plain; exit 5")
    assert (done.returncode, done.stdout) == (5, "plain\n")
    assert done.stderr == f"collins: client network unavailable ({why}); starting without it\n"
    assert not os.path.exists(config.file + ".err") and not strays(tmp_path)


def test_a_holder_that_never_answers(config, tmp_path, monkeypatch, capfd):
    monkeypatch.setattr(reachrun, "READY_S", 0.2)
    monkeypatch.setattr(reachrun, "LEAVE_S", 0.2)
    config.write(pasta=tool(tmp_path / "slow", "exec sleep 60\n"))
    ran = []
    assert reachrun.main([config.file, "--", "claude"], exec_fn=lambda *a: ran.append(a)) == 0
    assert ran == [("claude", ["claude"])]
    assert "pasta made no namespace" in capfd.readouterr().err
    assert not strays(tmp_path)  # it took no notice of its pipe, and was killed


@pytest.mark.parametrize("step", ["await_holder", "try_join"])
def test_an_interrupt_before_the_session_is_up_ends_the_launch(config, tmp_path, monkeypatch, capfd, step):
    """A Ctrl+C while the namespace is being made is the user's, not a step
    that failed: no session is started without it, and nothing is left."""
    start, spaces = reachrun.start_namespace, []

    def started(*args):
        spaces.append(start(*args))
        return spaces[-1]

    def interrupted(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(reachrun, "start_namespace", started)
    monkeypatch.setattr(reachrun, step, interrupted)
    ran = []
    assert reachrun.main([config.file, "--", "claude"], exec_fn=lambda *a: ran.append(a)) == 130
    (space,) = spaces
    assert space.gone and not os.path.exists(f"/proc/{space.pasta}")
    assert ran == [] and capfd.readouterr().err == ""
    assert not strays(tmp_path) and not os.path.exists(config.file + ".err")


def test_a_command_that_is_not_there(config):
    config.write(v=9)
    done = run(config, "/does/not/exist")
    assert done.returncode == 127 and "/does/not/exist: No such file or directory" in done.stderr


def test_the_holder_answers_a_config_it_cannot_read(config, tmp_path):
    config.write(pty=0)
    done = subprocess.run(
        [sys.executable, reachrun.__file__, "--holder", config.file],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    assert done.returncode == 0
    assert json.loads(done.stdout) == {"ready": False, "why": "its configuration names no session"}


# -- the line the holder says, and its pid


def namespace(**fields):
    return reachrun.Namespace(pasta=500, life=-1, status=-1, **fields)


def holder(line, children):
    return reachrun.await_holder(namespace(), read=lambda _fd, _s: line, children=lambda _pid: children)


def test_the_holder_is_pastas_one_child():
    assert holder(b'{"ready":true}\n', [77]) == 77


@pytest.mark.parametrize(
    ("line", "children", "why"),
    [
        (b"", [77], ""),
        (b'{"ready":true}', [77], ""),  # cut off
        (b'{"ready":1}\n', [77], ""),
        (b'{"ready":false,"why":"no nft"}\n', [77], "no nft"),
        (b'{"ready":false,"why":3}\n', [77], ""),
        (b"[true]\n", [77], ""),
        (b'{"ready":true}\n', [], "pasta has 0 children, not one"),
        (b'{"ready":true}\n', [77, 78], "pasta has 2 children, not one"),
    ],
)
def test_anything_else_is_no_holder(line, children, why):
    with pytest.raises(reachrun.Unavailable) as raised:
        holder(line, children)
    assert str(raised.value) == why


# -- the supervisor's wait

SESSION, PASTA = 600, 500
STOPPED = (signal.SIGTSTP << 8) | 0x7F


def supervise(*results, life=-1, kill_fails=False):
    """`supervise` over the results of waitpid: (exit status, signals sent)."""
    left, sent = list(results), []

    def waitpid(pid, options):
        assert pid == -1 and options & os.WUNTRACED
        result = left.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def kill(pid, signum):
        sent.append((pid, signum))
        if kill_fails and pid == SESSION:
            raise ProcessLookupError

    space = reachrun.Namespace(pasta=PASTA, life=life, status=-1)
    code = reachrun.supervise(SESSION, space, waitpid=waitpid, kill=kill)
    assert not left
    return code, sent, space


def test_the_sessions_status_is_handed_on():
    assert supervise((SESSION, 0))[:2] == (0, [])
    assert supervise((SESSION, 7 << 8))[:2] == (7, [])
    assert supervise((SESSION, signal.SIGTERM))[:2] == (143, [])
    assert supervise((SESSION, signal.SIGSEGV | 0x80))[:2] == (139, [])  # with a core


def test_a_stop_is_this_ones_too_and_going_on_is_the_sessions():
    code, sent, _space = supervise((SESSION, STOPPED), (SESSION, STOPPED), (SESSION, 3 << 8))
    assert code == 3
    assert sent == [(os.getpid(), signal.SIGSTOP), (SESSION, signal.SIGCONT)] * 2
    assert supervise((SESSION, STOPPED), (SESSION, 0), kill_fails=True)[0] == 0


def test_pasta_leaving_first_ends_nothing():
    read, life = os.pipe()
    code, sent, space = supervise((PASTA, signal.SIGKILL), (SESSION, 4 << 8), life=life)
    assert (code, sent) == (4, []) and space.gone and space.life == -1
    assert os.read(read, 1) == b""  # the holder's pipe is closed, so it leaves
    os.close(read)


def test_other_children_and_an_interrupted_wait():
    assert supervise(InterruptedError(), (1234, 0), (PASTA, STOPPED), (SESSION, 0))[:2] == (0, [])
    assert supervise(ChildProcessError())[0] == 1


# -- the probe


def probe(config, flags=ALL):
    tools = [config.doc[name] for name in ("pasta", "nft", "nsenter", "unshare")]
    return subprocess.run(
        [sys.executable, reachrun.__file__, "--probe", *tools, "--", *flags],
        capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip


def test_the_probe_is_the_launch_with_nothing_in_it(config, tmp_path):
    done = probe(config, NOBLE)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert (tmp_path / "pasta.args").read_text().split()[:4] == [*NOBLE, "--"]
    assert (tmp_path / "nsenter.args").read_text().endswith("/bin/sh -c :\n")
    assert not strays(tmp_path)


def test_the_probe_says_why_not(config, tmp_path):
    tool(tmp_path / "nft", "cat >/dev/null\necho 'nope' >&2\nexit 1\n")
    assert (probe(config).returncode, probe(config).stderr) == (1, "nope\n")
    tool(tmp_path / "nft", "cat >/dev/null\n")
    tool(tmp_path / "pasta", "echo first >&2\necho 'clone: Operation not permitted' >&2\nexit 1\n")
    assert probe(config).stderr == "clone: Operation not permitted\n"
    config.doc["pasta"] = "/does/not/exist"
    assert probe(config).returncode == 1
    assert probe(config, ["--quiet"]).returncode == 2
    assert not strays(tmp_path)


# -- a terminal of the session's: the join


@pytest.fixture
def launch_holder():
    """A process in the place of a launch's holder: (its pid, its start time)."""
    child = subprocess.Popen(["sleep", "60"])
    yield child.pid, reachrun.start_time(child.pid)
    child.kill()
    child.wait()


def join_line(config, holder, *command):
    pid, start = holder
    return [sys.executable, reachrun.__file__, "--join", config.file, str(pid), str(start), "--", *command]


def join(config, holder, *command, typed="\n", **kwargs):
    """The join as a panel shell's pty starts it."""
    return subprocess.run(
        join_line(config, holder, *command),
        input=typed, capture_output=True, text=True, timeout=30, check=False, **kwargs,
    )  # fmt: skip


def not_joined(why):
    return f"{reachrun.JOIN_LINE.format(why=why)}\n{reachrun.JOIN_KEY}\n"


def test_the_join_by_descriptors():
    assert reachrun.join_fd_argv("/usr/bin/nsenter", "/usr/bin/unshare", 1000, 1001, ["bash", "-l"]) == [
        "/usr/bin/nsenter", "--user=/proc/self/fd/3", "--net=/proc/self/fd/4", "--preserve-credentials", "--",
        "/usr/bin/unshare", "-U", "--map-user=1000", "--map-group=1001", "--",
        "bash", "-l",
    ]  # fmt: skip


def test_a_shell_joins_the_holders_namespaces(config, tmp_path, launch_holder):
    """Tried with nothing in it and then made: each time over the holder's own
    two namespaces, held open as 3 and 4, which the shell has neither of. The
    process is the same from the launcher to the shell, so it is the pty's."""
    body = open(config.doc["nsenter"]).read().removeprefix("#!/bin/sh\n")
    tool(tmp_path / "nsenter", f"readlink /proc/self/fd/3 /proc/self/fd/4 >> {tmp_path}/fds\n" + body)
    child = subprocess.Popen(
        join_line(config, launch_holder, "sh", "-c", "echo $$; ls /proc/$$/fd; exit 7"),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    out, err = child.communicate(timeout=30)
    assert (child.returncode, err) == (7, "")
    assert out.split() == [str(child.pid), "0", "1", "2"]
    joined = "--user=/proc/self/fd/3 --net=/proc/self/fd/4 --preserve-credentials -- " + config.doc["unshare"]
    user = " -U --map-user=1000 --map-group=1001 -- /bin/sh -c "
    close = 'exec "$@" 3<&- 4<&- sh sh -c echo $$; ls /proc/$$/fd; exit 7'
    ran = (tmp_path / "nsenter.args").read_text().splitlines()
    assert ran == [joined + user + ":", joined + user + close]
    names = [os.readlink(f"/proc/{launch_holder[0]}/ns/{name}") for name in ("user", "net")]
    assert (tmp_path / "fds").read_text().split() == names * 2


def test_a_joined_shell_has_none_of_the_configs_variables(config, launch_holder):
    """Its pty was given the session's, and the config is the agent's."""
    config.write(env={"NET_ONE": "s3cret", "PATH": "/mine:/usr/bin:/bin"})
    environ = {**os.environ, "NET_TWO": "the pty's"}
    done = join(config, launch_holder, "sh", "-c", 'echo "$NET_ONE|$NET_TWO"', env=environ)
    assert (done.returncode, done.stdout, done.stderr) == (0, "|the pty's\n", "")


def test_a_joined_shell_starts_with_the_signals_a_shell_gives_it(config, launch_holder):
    show = "print(next(l for l in open('/proc/self/status') if l.startswith('SigIgn')).split()[1])"
    plain = subprocess.run([sys.executable, "-c", show], capture_output=True, text=True, check=True)
    assert join(config, launch_holder, sys.executable, "-c", show).stdout == plain.stdout


REFUSED_JOIN = "exit 1\n"
# The first join works, the next finds no program: what an exec that fails is.
VANISHES = 'rm "$0"\n'

NO_JOIN = {
    "another process has the number": ({}, lambda pid, start: (pid, start + 1), reachrun.JOIN_ENDED),
    "the holder has gone": ({}, lambda pid, start: (2**22 + 7, start), reachrun.JOIN_ENDED),
    "no config": ({"v": 2}, None, "its configuration is not one this launcher knows"),
    "no nsenter": ({"nsenter": "/does/not/exist"}, None, "nsenter can't be run"),
    "bad variables": ({"env": 3}, None, "its configuration's variables can't be read"),
    "the join is refused": ({"nsenter": REFUSED_JOIN}, None, "the namespace can't be joined"),
    "the join can't be run": ({"nsenter": VANISHES}, None, None),
}


def test_the_holder_is_asked_after_its_namespaces_are_open(launch_holder):
    """The order is what tells a number that changed hands in between: asked
    before, the process named would be the holder and the one opened another's."""
    pid, start = launch_holder

    def open_here():
        """How many descriptors this process has of each of *pid*'s two."""
        ours = []
        for fd in os.listdir("/proc/self/fd"):
            with contextlib.suppress(FileNotFoundError):  # the listing's own
                ours.append(os.readlink(f"/proc/self/fd/{fd}"))
        return [ours.count(os.readlink(f"/proc/{pid}/ns/{name}")) for name in ("user", "net")]

    before, asked = open_here(), []

    def started(which):
        asked.append((which, open_here()))
        return start

    namespaces = reachrun.open_namespaces(pid, start, started=started)
    try:
        assert asked == [(pid, [count + 1 for count in before])]
        assert [os.fstat(fd).st_ino for fd in namespaces] == [
            os.stat(f"/proc/{pid}/ns/{name}").st_ino for name in ("user", "net")
        ]
    finally:
        for fd in namespaces:
            os.close(fd)


def test_a_holder_that_only_waits_to_be_reaped_is_no_holder(config, tmp_path, launch_holder, monkeypatch):
    """Its namespaces do not open; and were they open, its start time is none."""
    pid, start = launch_holder
    os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 10
    while reachrun.start_time(pid) is not None:
        assert time.monotonic() < deadline, "never over"
        time.sleep(0.01)
    assert os.path.exists(f"/proc/{pid}/stat")
    ran = tmp_path / "ran"
    done = join(config, launch_holder, "touch", str(ran))
    assert (done.returncode, done.stderr) == (reachrun.JOIN_FAILED, not_joined(reachrun.JOIN_ENDED))
    assert not ran.exists()
    with monkeypatch.context() as patched, pytest.raises(reachrun.Unavailable, match=reachrun.JOIN_ENDED):
        patched.setattr(os, "open", lambda *_args: -1)
        reachrun.open_namespaces(pid, start)


@pytest.mark.parametrize("name", NO_JOIN)
def test_what_cannot_be_joined_starts_no_shell(config, tmp_path, launch_holder, name):
    """And says so, and waits: a terminal whose program ends is closed, with
    what it said."""
    changes, holder, why = NO_JOIN[name]
    if changes.get("nsenter") in (REFUSED_JOIN, VANISHES):
        changes = {"nsenter": tool(tmp_path / "odd", changes["nsenter"])}
    config.write(**changes)
    named = holder(*launch_holder) if holder else launch_holder
    ran = tmp_path / "ran"
    done = join(config, named, "touch", str(ran))
    assert done.returncode == reachrun.JOIN_FAILED == 69 and done.stdout == ""
    if why is None:
        assert "(FileNotFoundError: " in done.stderr and done.stderr.endswith(f"\n{reachrun.JOIN_KEY}\n")
    else:
        assert done.stderr == not_joined(why)
    assert not ran.exists() and not strays(tmp_path)


def test_a_join_that_fails_only_when_it_is_made_starts_no_shell(config, tmp_path, launch_holder):
    """`nsenter` is the terminal's program by then, and its status the
    terminal's: nothing falls back to anything."""
    tool(tmp_path / "nsenter", f"[ -e {tmp_path}/tried ] && exit 3\ntouch {tmp_path}/tried\n")
    ran = tmp_path / "ran"
    done = join(config, launch_holder, "touch", str(ran))
    assert (done.returncode, done.stdout, done.stderr) == (3, "", "") and not ran.exists()


def waiting(config, holder, *command):
    """A join that failed, as it waits: the process."""
    child = subprocess.Popen(
        join_line(config, holder, *command),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )  # fmt: skip
    said = b""
    while not said.endswith(reachrun.JOIN_KEY.encode() + b"\n"):
        chunk = child.stderr.readline()
        assert chunk, said
        said += chunk
    return child


@pytest.mark.parametrize("ends", ["enter", "eof", "interrupt"])
def test_the_line_stays_until_the_person_has_read_it(config, tmp_path, launch_holder, ends):
    config.write(v=2)
    child = waiting(config, launch_holder, "touch", str(tmp_path / "ran"))
    try:
        # It keeps nothing of a namespace open for as long as that takes.
        assert sorted(os.listdir(f"/proc/{child.pid}/fd")) == ["0", "1", "2"]
        child.stdin.write(b"ls")
        child.stdin.flush()
        with pytest.raises(subprocess.TimeoutExpired):
            child.wait(0.3)
        if ends == "enter":
            child.stdin.write(b" -l\n")
            child.stdin.flush()
        elif ends == "eof":
            child.stdin.close()
        else:
            child.send_signal(signal.SIGINT)
        assert child.wait(10) == reachrun.JOIN_FAILED
        assert not (tmp_path / "ran").exists() and child.stdout.read() == b""
    finally:
        child.kill()
        child.communicate()


def test_an_interrupt_while_it_joins_starts_no_shell(config, tmp_path, launch_holder):
    config.write(nsenter=tool(tmp_path / "slow", f"touch {tmp_path}/trying\nwhile :; do sleep 0.05; done\n"))
    child = subprocess.Popen(
        join_line(config, launch_holder, "touch", str(tmp_path / "ran")),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )  # fmt: skip
    while not (tmp_path / "trying").exists():
        assert child.poll() is None
        time.sleep(0.01)
    child.send_signal(signal.SIGINT)
    out, err = child.communicate(timeout=30)
    assert (child.returncode, out, err) == (reachrun.JOIN_FAILED, b"", b"")
    assert not (tmp_path / "ran").exists() and not strays(tmp_path)


BAD_JOINS = [
    [], ["c"], ["c", "1"], ["c", "1", "2"], ["c", "1", "2", "--"], ["c", "1", "2", "sh"],
    ["c", "1", "--", "sh"], ["c", "0", "2", "--", "sh"], ["c", "1", "0", "--", "sh"],
    ["c", "-1", "2", "--", "sh"], ["c", "x", "2", "--", "sh"], ["c", "1", "2.0", "--", "sh"],
    ["c", " 1", "2", "--", "sh"],
    ["c", "\u0661", "2", "--", "sh"], ["c", "1", "9" * 5000, "--", "sh"], ["c", "1", "2", "3", "--", "sh"],
]  # fmt: skip


@pytest.mark.parametrize("argv", BAD_JOINS, ids=str)
def test_anything_else_is_no_join_and_runs_nothing(argv, capfd):
    ran = []
    assert reachrun.main(["--join", *argv], exec_fn=lambda *a: ran.append(a)) == 2
    assert ran == [] and capfd.readouterr().err == reachrun._USAGE + "\n"


def test_a_join_never_runs_its_command_plainly(config, monkeypatch, launch_holder):
    """Whatever goes wrong, and wherever: that road is another role's."""
    ran, said = [], []
    monkeypatch.setattr(reachrun, "run_plainly", lambda *args: ran.append(args))
    monkeypatch.setattr(reachrun, "_say_not_joined", said.append)
    monkeypatch.setattr(os, "execv", lambda *args: ran.append(args))
    steps = ("read_config", "open_namespaces", "_place", "try_join")
    for failing in steps:
        with monkeypatch.context() as patched:
            for step in steps[1:]:
                patched.setattr(reachrun, step, lambda *_args, **_kw: None)
            patched.setattr(reachrun, failing, lambda *_args, **_kw: 1 / 0)
            argv = ["--join", config.file, *map(str, launch_holder), "--", "sh"]
            assert reachrun.main(argv, exec_fn=lambda *a: ran.append(a)) == reachrun.JOIN_FAILED
    assert ran == [] and said == ["ZeroDivisionError: division by zero"] * len(steps)
