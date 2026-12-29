# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""An interruption as the service finds it (`ServiceCore.adopt_ptys`, spec
~/specs/collins/resume-after-crash.md §3.3 to §3.5): the plan written before
the rows go, this run put on record after them, and neither where the keeper
could not be read. The classifier itself is `tests/test_crashresume.py`'s."""

import json
import os
import shutil
import signal
import time
from types import SimpleNamespace

import pytest
from test_keeper import ENV, KeeperProcess, kill_child, make_server, pump
from test_keeper import Recorder as Rows

from collins import crashresume
from collins.service import keeper
from collins.service.core import ServiceCore

APP, OTHER = "com.example.Here", "com.example.Elsewhere"
BOOT, LAST_BOOT = "boot-now", "boot-before"
STATE_WRITES = (
    "set_interruption", "remove_pty", "remove_ptys", "set_service_run", "set_resume_on_start",
    "set_auto_resumed", "set_pty",
)


def sid(n: int) -> str:
    return f"{n:08x}-4b5a-4978-8796-a5b4c3d2e1f0"


class FakeKeeper:
    """A connected keeper that holds *entries*; None: its list can't be read."""

    connected = True
    pid = None
    socket_path = "/nonexistent"

    def __init__(self, entries=()):
        self.entries = entries

    def list(self, with_fds=True):
        if self.entries is None:
            raise keeper.KeeperError(74, "the keeper's list and its fds differ")
        return list(self.entries)

    def close(self):
        pass


def agent(session, **more):
    grid = {"cols": 80, "rows": 24}
    return {"kind": "agent", "cwd": "/home/user/alpha", **grid, "session": session, "cli": True, **more}


@pytest.fixture
def last(app_state, projects_dir, tmp_path):
    """What the last service left: its run, and its rows. `last.start(...)` is
    the next one, its state's writes in `last.wrote`."""

    class Last:
        state = app_state.AppState()
        ids = projects_dir[1]
        root = projects_dir[0]
        wrote: list[tuple] = []
        saves: list[bool] = []  # each save of it, and whether it was durable

        def left(self, *rows, boot=LAST_BOOT, stopped=0.0, app=APP, ended=()):
            for number, row in enumerate(rows, 1):
                self.state.set_pty(app, number, row)
            run = {"boot": boot, "started": 1000.0, "stopped": stopped, "keeper": [42, 7]}
            self.state.set_service_run(app, **run, ended=list(ended))

        def start(self, boot=BOOT, word=crashresume.KEEPER_STARTED_CLEAN, client=None):
            self.state = app_state.AppState()
            self.wrote = []
            for name in STATE_WRITES:
                real = getattr(self.state, name)

                def spy(*args, _name=name, _real=real, **fields):
                    self.wrote.append((_name, *args))
                    return _real(*args, **fields)

                setattr(self.state, name, spy)
            self.saves, save = [], self.state.save

            def saved(durable=False):
                self.saves.append(durable)
                save(durable=durable)

            self.state.save = saved
            core = ServiceCore(state=self.state, state_dir=tmp_path / "pty", app_id=APP)
            core.attach_keeper(client if client is not None else FakeKeeper())
            core.set_start_facts(boot, word)
            assert core.adopt_ptys() == []
            return core

        def plan(self):
            """As the next process would read it."""
            return app_state.AppState().get_interruption(APP)

    return Last()


def test_the_plan_is_on_the_disk_before_the_rows_go(last):
    one, two = last.ids["alpha1"], last.ids["beta1"]
    shell = {"kind": "shell", "cwd": "/tmp", "cols": 80, "rows": 24, "history": one}
    last.left(agent(one), shell, agent(two), agent(sid(9)))
    last.state.set_pty(OTHER, 1, agent(sid(8)))
    core = last.start()
    # Each once, in this order, with no row gone before the plan was written;
    # the four rows are one save, and it needs no sync.
    assert [name for name, *_ in last.wrote] == [
        "set_interruption", "remove_ptys", "set_service_run", "set_auto_resumed",
    ]
    assert last.saves == [True, False, True]
    plan = last.plan()
    assert (plan["kind"], plan["last_up"], plan["down"], plan["told"]) == ("crash", 1000.0, 0, False)
    sizes = [p.stat().st_size for p in (
        last.root / "-home-user-alpha" / f"{one}.jsonl",
        last.root / "-home-user-beta" / f"{two}.jsonl",  # not where its cwd says: found all the same
    )]
    assert all(sizes) and plan["entries"] == [
        {"session": one, "state": "pending", "size": sizes[0]},
        {"session": two, "state": "pending", "size": sizes[1]},
        {"session": sid(9), "state": "pending"},
    ]
    assert last.state.get_ptys(APP) == {} and set(last.state.get_ptys(OTHER)) == {1}
    run = last.state.get_service_run(APP)
    assert (run["boot"], run["stopped"], run["keeper"]) == (BOOT, 0, None)
    assert run["started"] >= plan["found"] > 1000.0
    core.shutdown()


def test_a_machine_that_was_shut_down_is_a_reboot_and_brings_what_the_stop_ended(last):
    last.left(agent(sid(1)), stopped=2000.0, ended=[sid(2), sid(1)])
    core = last.start()
    plan = last.plan()
    assert plan["kind"] == "reboot" and plan["down"] == 2000.0
    assert [e["session"] for e in plan["entries"]] == [sid(1), sid(2)]
    assert last.state.get_service_run(APP)["ended"] == []  # taken
    core.shutdown()


def test_what_another_app_ids_stop_ended_is_not_this_ones(last):
    """Nor is `resume_on_start`, the one list of every app id that shares the
    file: a start neither plans from it nor touches it."""
    last.state.set_resume_on_start([sid(4), sid(2)])
    last.left(stopped=2000.0, app=OTHER, ended=[sid(4)])
    last.left(stopped=2000.0, ended=[sid(2)])
    last.start()
    assert [e["session"] for e in last.plan()["entries"]] == [sid(2)]
    assert last.state.get_service_run(OTHER)["ended"] == [sid(4)]
    assert last.state.get_resume_on_start() == [sid(4), sid(2)]


@pytest.mark.parametrize("boot, word, planned", [
    (LAST_BOOT, crashresume.KEEPER_NONE, False),
    (LAST_BOOT, crashresume.KEEPER_REPLACED, False),
    (BOOT, crashresume.KEEPER_STARTED_CLEAN, True),
])
def test_what_a_stop_with_no_keeper_ended_comes_back_after_a_reboot_alone(last, boot, word, planned):
    """And either way it is the next start's alone to read: a later one has
    another stop's before it."""
    last.left(stopped=2000.0, ended=[sid(2)])
    last.start(boot=boot, word=word)
    plan = last.plan()
    assert ([e["session"] for e in plan["entries"]] == [sid(2)]) if planned else plan is None
    assert last.state.get_service_run(APP)["ended"] == []


def test_a_stop_cut_short_brings_back_nothing_of_the_one_before(last):
    """A stop that recorded itself and was killed there says nothing of the
    sessions it was ending, and an older stop's list is not taken for its own."""
    last.left(stopped=2000.0, ended=[sid(2)])
    last.start(boot=LAST_BOOT, word=crashresume.KEEPER_NONE).record_stopping()
    run = last.state.get_service_run(APP)
    assert run["stopped"] and run["ended"] == []
    last.start()
    assert last.state.get_service_run(APP)["boot"] == BOOT and last.plan() is None


def test_what_a_stop_ends_beside_a_keeper_is_on_its_run(last, monkeypatch):
    """The ptys forked while the keeper was lost: ended and recorded before the
    rest is left to the keeper, and the next boot brings them back with the
    kept ones' rows."""
    last.left()
    core = last.start()
    ptys = {n: SimpleNamespace(id=n, cli_runs=True) for n in (1, 2)}
    monkeypatch.setattr(core.ptys, "ptys", dict(ptys))
    monkeypatch.setattr(core.ptys, "suspend", lambda: None)
    core.sessions = {n: SimpleNamespace(pty_id=n, session=SimpleNamespace(session_id=sid(n))) for n in ptys}
    monkeypatch.setattr(core, "_end_record", lambda record: core.ptys.ptys.pop(record.pty_id))
    core.record_stopping()
    done = []
    core.stop_sessions(done=lambda: done.append(core.suspend(keep_resume=True)), only={1})
    pump(lambda: bool(done), timeout=8, what="the stop")
    run = last.state.get_service_run(APP)
    assert run["ended"] == [sid(1)] and run["stopped"]
    last.state.set_pty(APP, 2, agent(sid(2)))
    last.start(boot="boot-after")
    assert [e["session"] for e in last.plan()["entries"]] == [sid(2), sid(1)]


@pytest.mark.parametrize("boot, word", [
    (LAST_BOOT, crashresume.KEEPER_SAME), (LAST_BOOT, crashresume.KEEPER_STARTED_CLEAN), ("", "replaced"),
])
def test_no_interruption_drops_the_rows_and_writes_no_plan(last, boot, word):
    last.left(agent(sid(1)))
    core = last.start(boot=boot, word=word)
    assert "set_interruption" not in [name for name, *_ in last.wrote]
    assert last.plan() is None and last.state.get_ptys(APP) == {}
    assert last.state.get_service_run(APP)["boot"] == boot
    core.shutdown()


def test_an_interruption_that_took_nothing_to_resume_writes_no_plan(last):
    last.left({"kind": "shell", "cwd": "/tmp"}, agent(sid(1), cli=False), agent(sid(2), fork=True))
    last.start()
    assert last.plan() is None and last.state.get_ptys(APP) == {}


@pytest.mark.parametrize("how", ["its list", "its protocol"])
def test_a_keeper_that_cannot_be_read_leaves_everything_as_it_was(last, app_state, tmp_path, how):
    """Its sessions live: no plan, no row gone, and the record stays the last
    readable start's, which the next one is judged by; the stop included."""
    last.left(agent(sid(1)), stopped=2000.0, ended=[sid(2)])
    before = json.loads(app_state._STATE_FILE.read_text())
    state = app_state.AppState()
    core = ServiceCore(state=state, state_dir=tmp_path / "pty", app_id=APP)
    if how == "its list":
        core.attach_keeper(FakeKeeper(None))
    else:
        core.mark_keeper_unread("it speaks another protocol")
    core.set_start_facts(BOOT, crashresume.KEEPER_NONE)
    assert core.adopt_ptys() == [] and core.keeper_unread
    core.record_stopping()
    core._on_new_keeper(FakeKeeper())
    core.start_resume()
    after = json.loads(app_state._STATE_FILE.read_text())
    assert after == before and after["ptys"][APP]
    core.shutdown()


@pytest.mark.parametrize("boot, word", [
    (BOOT, crashresume.KEEPER_STARTED_CLEAN), (LAST_BOOT, crashresume.KEEPER_REPLACED),
], ids=["reboot", "killed"])
@pytest.mark.parametrize("broken", [
    {"pid": "x"}, {"pid": None}, {"id": "x"}, {"id": True}, {"fd": None}, None,
], ids=str)
def test_an_entry_of_the_list_that_cannot_be_read_is_an_unread_keeper(
    last, app_state, tmp_path, boot, word, broken
):
    """The keeper holds that pty: were it passed over, its row would name a
    session that runs as one to start again. The other entries' descriptors
    are closed, and nothing of theirs is adopted."""
    last.left(agent(sid(1)), agent(sid(2)), stopped=2000.0, ended=[sid(3)])
    before = json.loads(app_state._STATE_FILE.read_text())
    mine = [os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC) for _ in range(2)]
    entries = [{"id": n, "pid": os.getpid(), "fd": fd, "alive": True} for n, fd in enumerate(mine, 1)]
    held = [entries[0], {**entries[1], **broken} if broken is not None else "junk"]
    closed, close = [], os.close
    core = ServiceCore(state=app_state.AppState(), state_dir=tmp_path / "pty", app_id=APP)
    core.attach_keeper(FakeKeeper(held))
    core.set_start_facts(boot, word)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "close", lambda fd: (closed.append(fd), close(fd))[1])
        assert core.adopt_ptys() == []
    handed = [e["fd"] for e in held if isinstance(e, dict) and e["fd"] is not None]
    assert closed == handed
    for fd in set(mine) - set(handed):
        close(fd)  # the one no entry said
    assert core.keeper_unread and core.keeper_unread_reason == "an entry of its list could not be read"
    assert core.ptys.ptys == {} and core.sessions == {}
    core.start_resume()
    after = json.loads(app_state._STATE_FILE.read_text())
    assert after == before and len(after["ptys"][APP]) == 2
    core.shutdown()


def test_what_the_last_start_left_unfinished_goes_on(last):
    entries = [{"session": sid(1), "state": "resumed"}, {"session": sid(2), "state": "pending", "size": 5}]
    run = {"boot": "b", "started": 1, "stopped": 0, "keeper": None}
    left = crashresume.new_plan("reboot", entries, run, 900.0)
    last.state.set_interruption(APP, left)
    last.left()
    core = last.start()
    assert last.plan() == left  # nothing new: taken up where it was
    core.store = SimpleNamespace(scanned=True)
    core.start_resume()
    assert not core._resumer._found_now  # and its age counts
    core.stop_resume()
    last.left(agent(sid(3)))
    last.start()
    plan = last.plan()
    assert plan["kind"] == "crash" and [e["session"] for e in plan["entries"]] == [sid(3), sid(2)]


def test_stamps_older_than_the_guards_window_go_at_a_start(last):
    now = time.time()
    last.state.set_auto_resumed({sid(1): now - crashresume.LOOP_WINDOW_S - 5, sid(2): now - 60})
    last.left()
    last.start()
    assert set(last.state.get_auto_resumed()) == {sid(2)}


def test_a_state_that_cannot_be_written_stops_neither_the_start_nor_the_stop(last, monkeypatch, caplog):
    last.left(agent(sid(1)), agent(sid(2)))

    def full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(last.state.__class__, "save", full)
    core = last.start()
    names = [name for name, *_ in last.wrote]
    assert {"set_interruption", "remove_ptys", "set_service_run"} <= set(names)
    assert last.state.get_ptys(APP) == {}
    core.record_stopping()
    assert core.suspend() == 0
    for said in ("plan was not", "the lost rows was not", "run was not recorded", "was not updated"):
        assert said in caplog.text
    monkeypatch.undo()


def test_a_plan_is_taken_up_and_a_stop_leaves_it(last, monkeypatch, caplog):
    """`tests/test_resumer.py` has what becomes of it."""
    monkeypatch.setenv("COLLINS_RESUME_SETTLE_S", "0.1")  # nothing to a service with no debug API
    last.left(agent(sid(1)), agent(sid(2)), stopped=2000.0)
    core = last.start()
    core.start_resume()
    assert core._resumer is None  # a core with no store has nothing to resume from
    core.store = SimpleNamespace(scanned=True)
    core.start_resume()
    assert "interruption (reboot): 2 session(s) to look at" in caplog.text
    assert core._resumer._settle_ms == 5000 and core._resumer._stagger_ms == 3000
    assert core._resumer._found_now
    core.stop_resume()
    core.stop_resume()
    assert core._resumer is None and len(last.plan()["entries"]) == 2
    core.debug = True
    core.start_resume()
    assert core._resumer._settle_ms == 100 and core._resumer._stagger_ms == 3000
    core.stop_resume()
    core.state.set_interruption(APP, None)
    caplog.clear()
    core.start_resume()
    assert caplog.text == "" and core._resumer is None


def test_a_plan_waits_with_the_rows_for_a_keeper_that_can_be_read(last):
    """What the last start left unfinished may run in it."""
    last.left(agent(sid(1)), stopped=2000.0)
    core = last.start()
    plan = last.plan()
    core.store = SimpleNamespace(scanned=True)
    core.keeper_unread = True
    core.start_resume()
    assert core._resumer is None and last.plan() == plan


def test_a_core_with_no_state_records_nothing(tmp_path):
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True, app_id=APP)
    core.set_start_facts(BOOT, crashresume.KEEPER_NONE)
    assert core.adopt_ptys() == []
    core.record_stopping()
    core.start_resume()


# -- with a keeper of its own -----------------------------------------------------------


@pytest.fixture
def runtime(short_runtime):
    return str(short_runtime)


def test_the_run_names_its_keeper_and_when_its_stop_began(last, runtime):
    proc = KeeperProcess(runtime)
    try:
        last.left(boot=BOOT)
        client = proc.client()
        core = last.start(client=client, word=crashresume.KEEPER_SAME)
        mine = [proc.pid, keeper.pid_start(proc.pid)]
        assert last.state.get_service_run(APP)["keeper"] == mine
        core.record_stopping()
        run = last.state.get_service_run(APP)
        assert run["stopped"] >= run["started"] > 1000.0 and run["keeper"] == mine
    finally:
        proc.close()


def test_a_keeper_that_takes_a_lost_ones_place_is_told_of(runtime, tmp_path):
    first, second, told = KeeperProcess(runtime), [], []

    def restart():
        second.append(KeeperProcess(runtime))
        return second[0].client()

    server = make_server(tmp_path, first.client(), Rows(), keeper_restart=restart, on_keeper=told.append)
    try:
        server.spawn("shell", ["cat"], "/tmp", ENV, 80, 24)
        first.stop(signal.SIGKILL)
        pump(lambda: bool(told), timeout=8, what="the replacement keeper")
        assert told == [server.keeper] and told[0].pid == second[0].pid
        assert keeper.client_identity(told[0]) == [second[0].pid, keeper.pid_start(second[0].pid)]
    finally:
        server.shutdown()
        pump(lambda: not server.ptys, timeout=8, what="the ptys to end")
        for proc in (first, *second):
            proc.close()


# -- a real service -------------------------------------------------------------------------


def test_a_service_tells_a_restart_from_a_reboot_a_crash_and_a_kill(tmp_path):
    """The whole of a start, in processes of their own: the session of a
    service that was restarted is adopted; those of one that went down with its
    keeper are found, by the boot and by what the last run said of itself."""
    from liveservice import LiveService

    from collins.api.client import SocketLink

    live = LiveService(tmp_path, app_id="com.example.Interrupted", keeper=True)
    live.log = tmp_path / "service.log"
    live.env.update(
        SHELL="/bin/sh", COLLINS_BOOT_ID="boot-1", COLLINS_LOG="WARNING", COLLINS_DEBUG_API="1",
        COLLINS_RESUME_SETTLE_S="0.1",
    )
    tools, cwd = tmp_path / "bin", tmp_path / "work"
    tools.mkdir()
    cwd.mkdir()
    (tools / "claude").write_text(
        '#!/bin/sh\n[ "$1" = agents ] && { echo "[]"; exit 0; }\n'
        '[ "$1" = --help ] && { echo "  --session-id <uuid>"; exit 0; }\nsleep 300\n'
    )
    (tools / "claude").chmod(0o755)
    live.env["PATH"] = f"{tools}:{live.env['PATH']}"
    children = []

    def session() -> dict:
        """A new session on the service, its row once its CLI is up."""
        link = SocketLink(live.socket, app_id=live.app_id, device="a")
        link.connect()
        try:
            client = link.pty_client(lambda *a: None, lambda e: None)
            spawn = {"t": "spawn", "kind": "agent", "cwd": str(cwd), "cols": 80, "rows": 24}
            pty = client.request(spawn)["pty"]
            children.append(rows()[str(pty)]["pid"])
            pump(lambda: rows()[str(pty)].get("cli"), timeout=15, what="the CLI on record")
            return rows()[str(pty)]
        finally:
            link.shutdown()

    def rows() -> dict:
        return live.state().get("ptys", {}).get(live.app_id, {})

    def run() -> dict:
        return live.state()["service_runs"][live.app_id]

    def down(sig: int, boot: str) -> None:
        """The service and its keeper gone, the machine up again as *boot*."""
        if sig == signal.SIGTERM:
            live.stop()
            assert run()["stopped"] > 0 and rows()
            live.stop_keeper()
        else:
            live.keeper_proc.kill()
            live.proc.kill()
            live.proc.wait(10)
        live.keeper_proc.wait(10)
        live.proc = None
        live.env["COLLINS_BOOT_ID"] = boot

    def found(kind: str) -> bool:
        """An interruption of that kind, gone through: the session was never
        spoken to, so has no transcript, and there is nothing to resume."""
        pump(lambda: live.state()["interruptions"] == {}, timeout=15, what="the plan's end")
        first, last = said()
        assert last == f"interruption ({kind}): done: nothing to resume"
        return first == f"interruption ({kind}): 1 session(s) to look at" and rows() == {}

    def said() -> list[str]:
        lines = [line for line in live.log.read_text().splitlines() if "interruption (" in line]
        live.log.write_text("")
        return [line[line.index("interruption (") :] for line in lines]

    try:
        live.start()
        row = session()
        assert row["minted"] and "fork" not in row
        assert run()["boot"] == "boot-1" and run()["stopped"] == 0
        assert run()["keeper"] == [live.keeper_proc.pid, keeper.pid_start(live.keeper_proc.pid)]
        assert live.stop() == 0  # an ordinary restart: the keeper has it
        live.proc = None
        live.start()
        assert [r["pid"] for r in rows().values()] == children and run()["stopped"] == 0
        assert said() == []

        down(signal.SIGTERM, "boot-2")
        live.start()
        assert found("reboot")

        session()
        down(signal.SIGKILL, "boot-3")
        live.start()
        assert found("crash")

        session()
        down(signal.SIGKILL, "boot-3")
        live.start()
        assert found("killed")
    finally:
        live.close()
        for child in children:
            kill_child(child)
        shutil.rmtree(live.runtime, ignore_errors=True)
