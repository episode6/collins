# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What the web interface starts (`collins/service/weblaunch.py`,
`SessionStarter.start_unparented`): the form's defaults, what is refused of it,
where each prompt ends, and what a launch's page says, on the fake clock and
sessions of tests/test_startsession.py. The routes are test_web_routes.py's, and
the whole road, over HTTPS with a staged CLI, is scripts/check_web_listener.py's.
"""

import json
import os
from types import SimpleNamespace

import pytest
from test_startsession import Clock, FakeSession

from collins import chats, claudemodels, newchat, sandboxplan, sessions, trust, webpages
from collins.api.protocol import ALREADY_RUNNING_MSGID
from collins.models import CHATS_GROUP
from collins.providers import ClaudeProvider
from collins.remotelink import LinkCache
from collins.service import startsession, webdrafts, weblaunch
from collins.service.core import HELD_BY_KEEPER_MSGID, ServiceCore
from collins.service.startsession import DEADLINE_MS, GIVE_UP_MS, SessionStarter
from collins.service.storefeed import StoreFeed
from collins.service.weblaunch import Launcher
from collins.sessions import Session
from collins.store import SessionStore

ALPHA = ("proj", "alpha")
MODELS = [
    claudemodels.ClaudeModel("claude-opus-9", "Claude Opus 9", "2026-01-01", ("low", "high", "max")),
    claudemodels.ClaudeModel("claude-opus-8", "Claude Opus 8", "2025-01-01", None),
    claudemodels.ClaudeModel("claude-haiku-9", "Claude Haiku 9", "2026-01-01", ()),
]


class LaunchCore:
    """A `ServiceCore` as far as a launch asks: a real store and state, and
    sessions that are `FakeSession`s."""

    notifications = None
    session_opened = ServiceCore.session_opened

    def __init__(self, app_state) -> None:
        self.state = app_state.AppState(migrate=True, device=False)
        self.draft_copies = {}
        self.store = SessionStore(self.state)
        self.ids: set[str] = set()
        self.feed = StoreFeed(self.store, self.state, lambda: self.ids)
        self.sessions: dict[int, SimpleNamespace] = {}
        self.asked: list[dict] = []
        self.closed: list[FakeSession] = []
        self.refusal: dict | None = None
        self.cli = "/bin/claude"
        self.boxes = True  # one can be made
        self.app_id = "com.example.App"
        self.pending = False  # a resume's worktree is being put back
        self.clock = Clock()
        self.starter = SessionStarter(self, self.clock.timeout_add, self.clock.source_remove)

    def ask(self, message):
        if message["t"] == "close":
            assert message["mode"] == "kill"
            self.closed.append(self.sessions.pop(message["pty"]).session)
            return {"ok": True}
        assert message["t"] == "spawn"
        self.asked.append(message)
        if self.refusal is not None:
            return {"ok": False, **self.refusal}
        session = FakeSession(message["cwd"])
        session.transcript_path = None
        session.launch_pending = self.pending
        session.sandboxed = bool(message.get("sandbox")) and self.boxes
        session.provider = SimpleNamespace(transcript_for_id=lambda _cwd, _id: None)
        pty = 100 + len(self.asked)
        self.sessions[pty] = SimpleNamespace(
            pty_id=pty, session=session, pty=lambda: SimpleNamespace(exit_status=3), cli_ever_ran=False
        )
        return {"ok": True, "pty": pty}

    def reach_child(self, *_args):
        pass

    def held_msgid(self, _cwd):
        return ""

    def show_pty(self, *_args):
        raise AssertionError("no session asked for this one")

    def cli_found(self):
        return self.cli

    def _get_setting(self, key):
        return self.state.get_setting(key)

    def _session_starter(self):
        return self.starter

    resume_request = ServiceCore.resume_request

    def last(self) -> FakeSession:
        return self.sessions[max(self.sessions)].session

    def drafts(self) -> list[dict]:
        return list(self.state.get_new_chat_drafts().values())


@pytest.fixture
def rig(app_state, tmp_path, monkeypatch):
    """A project `alpha`, trusted, no checkout, on a machine with a sandbox."""
    work = tmp_path / "alpha"
    work.mkdir()
    config = tmp_path / "claude.json"
    monkeypatch.setattr(trust, "_CONFIG_FILE", config, raising=False)
    trusted = {str(work)}
    monkeypatch.setattr(trust, "is_trusted", lambda cwd: cwd in trusted)
    monkeypatch.setattr(trust, "trust_dir", lambda cwd: trusted.add(cwd) or True)
    monkeypatch.setattr(chats, "CHATS_DIR", tmp_path / "chats")
    monkeypatch.setattr(sandboxplan, "probe_reason", lambda: "")
    monkeypatch.setattr(claudemodels, "cached_models", lambda: MODELS)
    monkeypatch.setattr(claudemodels, "refresh_is_due", lambda: False)
    monkeypatch.setattr(claudemodels, "cli_default_model", lambda cwd=None, settings=None: "claude-opus-9")
    monkeypatch.setattr(claudemodels, "cli_default_effort", lambda *_args: "high")
    core = LaunchCore(app_state)
    core.store.add_project(str(work))
    now = SimpleNamespace(s=1000.0)
    launcher = Launcher(core, lambda: now.s, lambda work: work())
    links = LinkCache()

    def start(prompt="do it", key=ALPHA, device="phone", **fields):
        shown = launcher.form(key)
        return launcher.start(key, device, {"prompt": prompt, "boxes": " ".join(shown["boxes"]), **fields})

    return SimpleNamespace(
        core=core, launcher=launcher, start=start, work=work, trusted=trusted, now=now,
        page=lambda launch, device="phone": launcher.page(launch, device, links),
        wait=core.clock.advance,
    )  # fmt: skip


# -- the form ----------------------------------------------------------------------------------


@pytest.mark.parametrize("on", [True, False])
def test_the_boxes_are_the_windows_defaults(rig, on):
    """`newchat`'s rules, which the window's screen asks too, for the same state."""
    (rig.work / ".git").mkdir()
    state = rig.core.state
    state.set_project_sandbox("alpha", on)
    state.set_project_worktree("alpha", on)
    assert rig.launcher.form(ALPHA)["boxes"] == {
        "sandboxed": newchat.effective_sandbox(None, state.sandbox_for_project("alpha"), True),
        "worktree": newchat.effective_worktree(None, state.worktree_for_project("alpha"), True),
    } == {"sandboxed": on, "worktree": on}


def test_a_box_is_there_only_where_it_means_something(rig, monkeypatch):
    rig.core.state.set_project_sandbox("alpha", True)
    rig.core.state.set_project_worktree("alpha", True)
    assert rig.launcher.form(ALPHA)["boxes"] == {"sandboxed": True}  # no checkout
    (rig.work / ".git").write_text("gitdir: elsewhere")  # a worktree's is a file
    assert set(rig.launcher.form(ALPHA)["boxes"]) == {"sandboxed", "worktree"}
    for reason in (None, sandboxplan.REASON_NO_BWRAP):
        monkeypatch.setattr(sandboxplan, "probe_reason", lambda reason=reason: reason)
        assert set(rig.launcher.form(ALPHA)["boxes"]) == {"worktree"}
    rig.trusted.clear()
    assert rig.launcher.form(ALPHA)["boxes"]["trust"] is False
    assert rig.launcher.form(CHATS_GROUP)["boxes"] == {}
    assert rig.launcher.form(("fav", "")) is None


def test_the_defaults_are_read_where_the_session_will_run(rig, monkeypatch):
    """The CLI's own default model and effort come from `claudemodels`, as the
    window's pickers have them, for the project's folder and each model."""
    monkeypatch.setattr(claudemodels, "cli_default_model", lambda cwd=None, settings=None: f"model-of {cwd}")
    levels = {None: "nothing", "claude-opus-9": "max", "claude-opus-8": "bogus"}
    monkeypatch.setattr(
        claudemodels, "cli_default_effort",
        lambda cwd=None, model=None, settings=None: (
            levels.get(model, "low") if cwd == str(rig.work) else ""
        ),
    )  # fmt: skip
    form = rig.launcher.form(ALPHA)
    own = f"model-of {rig.work}"
    assert form["own_model"]["label"] == claudemodels.model_label(own, MODELS)
    assert form["own_model"]["own_effort"] == "low"
    listed = {model["id"]: model for family in form["families"] for model in family["models"]}
    assert [family["name"] for family in form["families"]] == ["Opus", "Haiku"]
    assert {key: model["own_effort"] for key, model in listed.items()} == {
        "claude-opus-9": "max", "claude-opus-8": "", "claude-haiku-9": "low",
    }  # fmt: skip
    assert {key: model["efforts"] for key, model in listed.items()} == {
        "claude-opus-9": ("low", "high", "max"), "claude-opus-8": None, "claude-haiku-9": (),
    }  # fmt: skip
    chat = rig.launcher.form(CHATS_GROUP)
    assert chat["own_model"]["label"] == claudemodels.model_label(f"model-of {chats.CHATS_DIR}", MODELS)


def test_the_settings_are_read_once_and_say_what_the_window_reads(rig, monkeypatch, tmp_path):
    """Whatever files there are, and one reading of them for every model."""
    monkeypatch.undo()
    monkeypatch.setattr(claudemodels, "cached_models", lambda: MODELS)
    monkeypatch.setattr(claudemodels, "refresh_is_due", lambda: False)
    monkeypatch.setattr(claudemodels, "_MANAGED_SETTINGS", tmp_path / "managed.json")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    for pinned in ("ANTHROPIC_MODEL", "CLAUDE_CODE_EFFORT_LEVEL"):
        monkeypatch.delenv(pinned, raising=False)
    (tmp_path / "settings.json").write_text(json.dumps({
        "model": "claude-opus-8", "effortLevel": "high",
        "modelSettings": {"claude-opus-9": {"effortLevel": "max"}, "claude-opus-8": {"effortLevel": "low"}},
    }))  # fmt: skip
    (rig.work / ".claude").mkdir()
    (rig.work / ".claude" / "settings.json").write_text(json.dumps({"env": {"ANTHROPIC_MODEL": "x"}}))
    read, seen = claudemodels.cli_settings, []
    monkeypatch.setattr(claudemodels, "cli_settings", lambda cwd=None: seen.append(cwd) or read(cwd))
    form = rig.launcher.form(ALPHA)
    assert seen == [str(rig.work)]
    own, cwd = claudemodels.cli_default_model(str(rig.work)), str(rig.work)
    assert form["own_model"]["label"] == claudemodels.model_label(own, MODELS) == "Claude Opus 8"
    assert form["own_model"]["own_effort"] == claudemodels.cli_default_effort(cwd, own) == "low"
    listed = [model for family in form["families"] for model in family["models"]]
    assert {model["id"]: model["own_effort"] for model in listed} == {
        model.id: claudemodels.cli_default_effort(cwd, model.id) for model in MODELS
    } == {"claude-opus-9": "max", "claude-opus-8": "low", "claude-haiku-9": "high"}


def test_a_stale_catalog_is_asked_for_on_the_worker_now_and_then(rig, monkeypatch):
    """Each page would ask, on a machine that is offline."""
    jobs = []
    monkeypatch.setattr(claudemodels, "refresh_is_due", lambda: True)
    launcher = Launcher(rig.core, lambda: rig.now.s, jobs.append)
    launcher.form(ALPHA)
    launcher.form(CHATS_GROUP)
    assert jobs == [claudemodels.available_models]
    rig.now.s += weblaunch.MODELS_AGAIN_S
    launcher.form(ALPHA)
    assert len(jobs) == 2
    launcher = Launcher(rig.core, run=lambda _work: 1 / 0)
    assert launcher.form(ALPHA)["families"]


def test_when_the_catalog_is_due(monkeypatch, tmp_path):
    monkeypatch.setattr(claudemodels, "_load_disk_once", lambda: None)
    for cached, due in ((None, True), (MODELS, False)):
        monkeypatch.setattr(claudemodels, "_serve_cache", lambda cached=cached: cached)
        assert claudemodels.refresh_is_due() is due


# -- what is refused, with the form and its text again ---------------------------------------------


@pytest.mark.parametrize(
    "fields, said",
    [
        ({"prompt": ""}, weblaunch.NO_PROMPT),
        ({"prompt": " \r\n\t "}, weblaunch.NO_PROMPT),
        ({"prompt": "é" * (weblaunch.PROMPT_MAX + 1)}, weblaunch.LONG_PROMPT),
        ({"model": "claude-opus-7"}, weblaunch.NO_SUCH_MODEL),
        ({"model": "--dangerously-skip-permissions"}, weblaunch.NO_SUCH_MODEL),
        ({"effort": "extreme"}, weblaunch.NO_SUCH_EFFORT),
        ({"effort": "medium"}, weblaunch.NOT_ITS_EFFORT),  # what the CLI's default takes
        ({"model": "claude-opus-9", "effort": "xhigh"}, weblaunch.NOT_ITS_EFFORT),
        ({"model": "claude-haiku-9", "effort": "low"}, weblaunch.NO_EFFORT),
    ],
)
def test_a_form_that_is_wrong_comes_back(rig, fields, said):
    launch, form = rig.start(**{"prompt": "my words", "worktree": "1", **fields})
    assert launch == "" and form["notice"][0] == said and rig.core.asked == []
    assert form["prompt"] == fields.get("prompt", "my words")
    assert form["effort"] == fields.get("effort", "")
    assert form["model"] in (fields.get("model", ""), "")
    assert form["boxes"] == {"sandboxed": False}  # as it was sent
    # What was refused with no text, or too much of it, is on the page alone.
    keeps = form["prompt"] == "my words"
    assert [draft["text"] for draft in rig.core.drafts()] == (["my words"] if keeps else [])


def test_a_level_nobody_can_say_a_model_does_not_take_is_taken(rig):
    assert rig.start(model="claude-opus-8", effort="medium")[0]
    assert rig.start(model="claude-haiku-9")[0]
    assert len(rig.core.asked) == 1  # the other waits for it: one folder, one queue


def test_the_longest_prompt_with_a_phones_line_ends(rig):
    prompt = "a\r\n" * (weblaunch.PROMPT_MAX // 2)
    assert rig.start(prompt)[0]
    rig.core.last().box = True
    rig.wait(2000)
    assert rig.core.last().typed == [prompt.replace("\r\n", "\n").strip()]


def test_a_folder_nobody_trusts(rig):
    rig.trusted.clear()
    launch, form = rig.start("my words", sandboxed="1")
    assert launch == "" and form["notice"][0] == weblaunch.NOT_TRUSTED
    assert (form["prompt"], form["boxes"]) == ("my words", {"sandboxed": True, "trust": False})
    # A form that is refused for something else trusts nothing.
    assert rig.start("", trust="1")[0] == "" and rig.trusted == set()
    assert rig.start(trust="1")[0]
    assert rig.trusted == {str(rig.work)} and len(rig.core.asked) == 1


def test_a_trust_that_cannot_be_written_is_none(rig, monkeypatch):
    rig.trusted.clear()
    monkeypatch.setattr(trust, "trust_dir", lambda _cwd: False)
    assert rig.start(trust="1")[1]["notice"][0] == weblaunch.NOT_TRUSTED and rig.core.asked == []


def test_the_starters_refusals_come_back_with_the_form(rig):
    rig.core.cli = ""
    launch, form = rig.start("my words")
    assert launch == "" and "claude" in form["notice"][0].lower() and form["prompt"] == "my words"
    rig.core.cli = "/bin/claude"
    rig.work.rmdir()
    launch, form = rig.start("my words")
    assert launch == "" and str(rig.work) in form["notice"][0] and form["prompt"] == "my words"
    rig.core.state.forget_virtual_project("alpha")
    assert rig.launcher.form(ALPHA)["notice"] == (weblaunch.NO_FOLDER, {})
    assert rig.start("my words")[1]["notice"][0] == weblaunch.NO_FOLDER and rig.core.asked == []


def test_a_start_that_breaks_comes_back_too(rig, monkeypatch):
    monkeypatch.setattr(rig.core, "_session_starter", lambda: 1 / 0)
    launch, form = rig.start("my words")
    assert launch == "" and form["notice"][0] == weblaunch.BROKEN and form["prompt"] == "my words"


# -- what is spawned ---------------------------------------------------------------------------------


@pytest.mark.parametrize("bypass", [True, False])
def test_the_choices_are_in_the_spawn(rig, bypass):
    (rig.work / ".git").mkdir()
    rig.core.state.set_setting("sandbox_bypass_permissions", bypass)
    assert rig.start(model="claude-opus-9", effort="max", sandboxed="1", worktree="1")[0]
    [spawn] = rig.core.asked
    assert (spawn["cwd"], spawn["model"], spawn["effort"]) == (str(rig.work), "claude-opus-9", "max")
    assert (spawn["sandbox"], spawn["worktree"], spawn["provider"]) == (True, True, "claude")
    assert spawn["permission_mode"] == ("bypassPermissions" if bypass else "")
    assert "sandbox_box" not in spawn and "sandbox_plan" not in spawn  # the session makes them


def test_no_box_no_bypass(rig):
    rig.core.state.set_setting("sandbox_bypass_permissions", True)
    rig.core.state.set_project_sandbox("alpha", True)
    assert rig.start()[0]  # unticked
    [spawn] = rig.core.asked
    assert not spawn.get("sandbox") and not spawn.get("permission_mode") and not spawn.get("worktree")


def test_a_box_the_form_did_not_have_yet_keeps_its_default(rig, monkeypatch):
    """The probe lands between the form and its Start: no session of a project
    that is sandboxed starts without."""
    rig.core.state.set_project_sandbox("alpha", True)
    assert rig.launcher.start(ALPHA, "phone", {"prompt": "x", "boxes": ""})[0]
    assert rig.core.asked[0]["sandbox"] is True
    # And a box that is not to be had is not asked for.
    monkeypatch.setattr(sandboxplan, "probe_reason", lambda: sandboxplan.REASON_NO_BWRAP)
    ticked = {"prompt": "y", "boxes": "sandboxed", "sandboxed": "1"}
    launch, _form = rig.launcher.start(ALPHA, "phone", ticked)
    rig.core.sessions.clear()
    rig.wait(2000)
    assert launch and not rig.core.asked[1].get("sandbox")


def test_one_queue_with_the_sessions_agents_start(rig):
    parent = SimpleNamespace(
        provider=ClaudeProvider(), sandboxed=False,
        current_agent_cwd=lambda: str(rig.work), current_permission_mode=lambda: None,
        current_model=lambda: "", current_effort=lambda: "", reach_asked=False,
    )  # fmt: skip
    rig.core.show_pty = lambda *_args: None
    answer = rig.core.starter.start(parent, {"prompt": "an agent's"})
    assert not answer.resolved
    launch, _form = rig.start("a person's")
    assert len(rig.core.asked) == 1 and rig.page(launch)["state"] == "queued"
    first = rig.core.last()
    first.box = True
    rig.wait(2000)
    assert first.typed == ["an agent's"]
    first.session_id, first.turn_seen = "one", True
    rig.wait(2000)
    assert len(rig.core.asked) == 2 and rig.page(launch)["state"] == "starting"


# -- where a prompt ends: typed, or a draft ---------------------------------------------------------


def started(rig, prompt="my words", **fields):
    launch, _form = rig.start(prompt, **fields)
    assert launch
    return launch


def test_a_prompt_is_typed_once(rig):
    launch = started(rig)
    session = rig.core.last()
    session.box = True
    rig.wait(2000)
    assert session.typed == ["my words"]
    session.session_id, session.turn_seen = "one", True
    rig.wait(GIVE_UP_MS * 2)
    assert session.typed == ["my words"] and rig.core.drafts() == [] and not rig.page(launch)["kept"]


def test_a_late_session_still_gets_it(rig):
    launch = started(rig)
    rig.wait(DEADLINE_MS + 5000)
    assert rig.page(launch)["state"] == "starting"
    rig.core.last().box = True
    rig.wait(2000)
    assert rig.core.last().typed == ["my words"] and rig.core.drafts() == []


def kept(rig, launch):
    [draft] = rig.core.drafts()
    assert (draft["text"], draft["provider"], draft["cwd"]) == ("my words", "claude", str(rig.work))
    page = rig.page(launch)
    assert page["kept"] and page["state"] == "failed" and page["text"]
    return draft


def test_a_shell_that_never_becomes_a_session_leaves_a_draft(rig):
    launch = started(rig, model="claude-opus-9", effort="max", sandboxed="1")
    rig.core.last().idle = True
    rig.wait(DEADLINE_MS + GIVE_UP_MS * 2)
    draft = kept(rig, launch)
    assert (draft["model"], draft["effort"], draft["sandbox"]) == ("claude-opus-9", "max", True)


def test_a_shell_that_ends_first_leaves_a_draft(rig):
    launch = started(rig)
    rig.core.sessions.clear()
    rig.wait(2000)
    kept(rig, launch)


def test_a_spawn_that_is_refused_leaves_a_draft(rig):
    rig.core.refusal = {"code": "failed", "msgid": "failed to start shell: {msg}", "args": {"msg": "no pty"}}
    launch = started(rig)
    kept(rig, launch)
    assert "no pty" in rig.page(launch)["text"][0]


def test_a_trust_that_is_gone_by_its_turn_leaves_a_draft(rig):
    started(rig, "the first")
    launch = started(rig)
    rig.trusted.clear()
    first = rig.core.last()
    first.box = True
    rig.wait(2000)
    first.session_id, first.turn_seen = "one", True
    rig.wait(2000)
    assert len(rig.core.asked) == 1
    kept(rig, launch)


def test_a_spawn_that_breaks_leaves_a_draft(rig, monkeypatch):
    monkeypatch.setattr(rig.core, "ask", lambda _message: 1 / 0)
    kept(rig, started(rig))


def test_somebody_elses_prompt_first_leaves_a_draft(rig):
    """Whoever opened the session at a window was there before it was typed."""
    launch = started(rig)
    session = rig.core.last()
    session.session_id, session.turn_seen = "one", True
    rig.wait(2000)
    assert session.typed == [] and [draft["text"] for draft in rig.core.drafts()] == ["my words"]
    page = rig.page(launch)
    assert page["kept"] and page["state"] == "running"


def test_a_service_that_stops_leaves_drafts(rig):
    launch, queued = started(rig), started(rig, "and then")
    assert rig.page(queued)["state"] == "queued"
    rig.core.starter.stop()
    assert sorted(draft["text"] for draft in rig.core.drafts()) == ["and then", "my words"]
    assert rig.page(launch)["kept"] and rig.page(queued)["kept"]


def test_a_draft_that_cannot_be_written_is_on_the_page(rig, monkeypatch):
    def full(*_args):
        raise OSError("no space left on device")

    monkeypatch.setattr(rig.core.state, "set_new_chat_draft", full)
    words = "my <words>\r\n"
    launch = started(rig, words)
    assert (rig.page(launch)["kept"], rig.page(launch)["prompt"]) == (None, "")
    rig.core.sessions.clear()
    rig.wait(2000)
    page = rig.page(launch)
    assert (page["state"], page["kept"], page["prompt"]) == ("failed", False, words)
    html = webpages.render_launch({**page, "remote_control": "on"}, "en")
    assert " readonly>\nmy &lt;words&gt;" in html and "could not be saved as a draft" in html
    # And none of its texts speaks of a draft that is not there.
    rig.core.boxes = False
    text, _args = rig.page(started(rig, "in a box", sandboxed="1"))["text"]
    assert "sandbox" in text and "draft" not in text


@pytest.mark.parametrize("answer", [startsession.NOT_SENT, startsession.STOPPED])
def test_a_person_is_not_told_what_an_agent_is(rig, answer):
    launch = started(rig)
    rig.launcher._launches[launch].answered = False, answer
    assert rig.page(launch)["text"] == (weblaunch.NOT_TYPED, {})


# -- a sandbox that was asked for, or nothing ----------------------------------------------------------


def no_box(rig, launch):
    [closed] = rig.core.closed
    assert closed.typed == [] and rig.core.sessions == {}
    draft = kept(rig, launch)
    assert draft["sandbox"] is True
    assert rig.page(launch)["text"] == (startsession.NO_SANDBOX, {})
    return draft


def test_no_box_no_session(rig):
    rig.core.boxes = False
    launch = started(rig, sandboxed="1")
    no_box(rig, launch)
    # The next one in the folder is not held up, and one that asks for none runs.
    started(rig, "and then")
    rig.core.last().box = True
    rig.wait(2000)
    assert rig.core.last().typed == ["and then"]


@pytest.mark.parametrize("late", [False, True])
def test_a_box_that_is_lost_when_the_worktree_is_refused(rig, late):
    """The second launch settles the sandbox again, answered or not."""
    form = {"prompt": "my words", "once": "ab", "boxes": "sandboxed", "sandboxed": "1"}
    launch, _form = rig.launcher.start(ALPHA, "phone", form)
    rig.wait(DEADLINE_MS + 1000 if late else 1000)
    assert rig.core.closed == [] and rig.page(launch)["state"] == "starting"
    session = rig.core.last()
    session.sandboxed = False
    session.box = True
    rig.wait(2000)
    no_box(rig, launch)
    # It came to nothing: the same form is a new attempt.
    assert rig.launcher.start(ALPHA, "phone", form)[0] != launch


def test_an_agents_start_without_its_box_goes_on(rig):
    """The rule is for the phone, which does not see the terminal's warning."""
    rig.core.boxes = False
    rig.core.state.set_project_sandbox("alpha", True)
    parent = SimpleNamespace(
        provider=ClaudeProvider(), sandboxed=False,
        current_agent_cwd=lambda: str(rig.work), current_permission_mode=lambda: None,
        current_model=lambda: "", current_effort=lambda: "", reach_asked=False,
    )  # fmt: skip
    rig.core.show_pty = lambda *_args: None
    rig.core.starter.start(parent, {"prompt": "an agent's"})
    session = rig.core.last()
    assert rig.core.asked[0]["sandbox"] is True and not session.sandboxed
    session.box = True
    rig.wait(2000)
    assert session.typed == ["an agent's"] and rig.core.closed == [] and rig.core.drafts() == []


# -- a launch's page ----------------------------------------------------------------------------------


def test_the_states_of_a_launch(rig, tmp_path):
    launch = started(rig)
    page = rig.page(launch)
    assert (page["state"], page["slow"], page["session"]) == ("starting", False, "")
    assert page["group"] == {"kind": "proj", "name": "alpha"} and not page["resumed"]
    rig.now.s += weblaunch.SLOW_S - 1
    assert not rig.page(launch)["slow"]
    rig.now.s += 1
    assert rig.page(launch)["slow"] and rig.page(launch)["state"] == "starting"
    session = rig.core.last()
    session.session_id = "one"
    transcript = tmp_path / "one.jsonl"
    record = {"type": "bridge-session", "bridgeSessionId": "cse_0123456789ab"}
    transcript.write_text(json.dumps(record) + "\n")
    session.transcript_path = transcript
    assert (rig.page(launch)["state"], rig.page(launch)["link"]) == ("running", "")  # its CLI is not up
    rig.core.ids.add("one")
    page = rig.page(launch)
    assert (page["state"], page["link"]) == ("link", "https://claude.ai/code/session_0123456789ab")
    assert page["session"] == ""  # it has no page of its own until the store has it
    rig.core.store._last_sessions = [Session("one", transcript, str(rig.work), "One", mtime=1.0, created=1.0)]
    rig.core.store._apply()
    assert rig.page(launch)["session"] == "one"


def test_a_minute_is_counted_from_the_start_and_not_from_the_queue(rig):
    started(rig)
    second = started(rig, "and then")
    rig.now.s += 300
    page = rig.page(second)
    assert (page["state"], page["slow"]) == ("queued", False)
    rig.core.sessions.clear()
    rig.wait(2000)
    assert (rig.page(second)["state"], rig.page(second)["slow"]) == ("starting", False)


def test_a_session_that_ended_with_its_prompt_typed_says_so(rig):
    launch = started(rig)
    rig.core.last().box = True
    rig.wait(DEADLINE_MS + 2000)
    rig.core.sessions.clear()
    page = rig.page(launch)
    assert (page["state"], page["kept"], page["prompt"]) == ("failed", None, "")


def test_a_launch_is_the_devices_that_made_it_for_half_an_hour(rig):
    launch = started(rig)
    assert rig.page(launch, "tablet") is None and rig.page("0" * 16) is None and rig.page("") is None
    rig.now.s += weblaunch.LAUNCH_LIFE_S - 1
    assert rig.page(launch)
    rig.now.s += 1
    assert rig.page(launch) is None


def test_there_are_fifty_at_most(rig):
    first = started(rig, "0")
    rest = [started(rig, f"{n + 1}") for n in range(weblaunch.LAUNCHES_MAX)]
    assert rig.page(first) is None and all(rig.page(launch) for launch in rest)


# -- a form that is sent twice ------------------------------------------------------------------------


def test_the_same_form_twice_is_one_session(rig):
    form = {"prompt": "my words", "once": "ab"}
    first = rig.launcher.start(ALPHA, "phone", {**form, "csrf": "1"})
    assert first[0] and rig.launcher.start(ALPHA, "phone", {**form, "csrf": "1"}) == first
    assert len(rig.launcher._launches) == 1
    # Other words, another form with the same words, another phone: another one.
    others = [
        rig.launcher.start(ALPHA, "phone", {**form, "prompt": "mine"})[0],
        rig.launcher.start(ALPHA, "phone", {**form, "once": "cd"})[0],
        rig.launcher.start(ALPHA, "tablet", form)[0],
    ]
    assert len({first[0], *others}) == 4


def test_one_that_failed_is_tried_again(rig):
    form = {"prompt": "my words", "once": "ab"}
    rig.core.refusal = {"code": "failed", "msgid": "no", "args": {}}
    first, _form = rig.launcher.start(ALPHA, "phone", form)
    rig.core.refusal = None
    second, _form = rig.launcher.start(ALPHA, "phone", form)
    assert second != first and rig.page(second)["state"] == "starting"


def test_one_that_has_its_prompt_is_not_tried_again(rig, monkeypatch):
    """An error of ours after the typing, which nothing of the session failed."""
    form = {"prompt": "my words", "once": "ab"}
    first = rig.launcher.start(ALPHA, "phone", form)
    session = rig.core.last()
    session.box = True
    rig.wait(2000)
    assert session.typed == ["my words"]
    monkeypatch.setattr(startsession._Spawn, "_poll", lambda _self: 1 / 0)
    rig.wait(2000)
    assert rig.launcher._launches[first[0]].answered == (False, startsession.SENT_NO_ID)
    assert rig.page(first[0])["state"] == "starting"
    assert rig.launcher.start(ALPHA, "phone", form) == first and len(rig.core.asked) == 1


def test_one_that_ended_at_once_is_tried_again(rig):
    form = {"prompt": "my words", "once": "ab"}
    first, _form = rig.launcher.start(ALPHA, "phone", form)
    rig.core.last().box = True
    rig.wait(2000)
    rig.core.sessions.clear()
    assert rig.page(first)["text"] == (weblaunch.ENDED, {})
    assert rig.launcher.start(ALPHA, "phone", form)[0] != first


def test_a_chat_that_is_sent_twice_has_one_folder(rig):
    form = {"prompt": "my words", "once": "ab"}
    assert rig.launcher.start(CHATS_GROUP, "phone", form) == rig.launcher.start(CHATS_GROUP, "phone", form)
    assert len(os.listdir(chats.CHATS_DIR)) == 1


# -- a chat --------------------------------------------------------------------------------------------


def test_a_chat_starts_in_a_folder_of_its_own(rig):
    rig.core.state.set_setting("sandbox_new_sessions", True)
    launch, _form = rig.start(key=CHATS_GROUP, model="claude-opus-9", sandboxed="1", worktree="1")
    [spawn] = rig.core.asked
    [folder] = os.listdir(chats.CHATS_DIR)
    assert spawn["cwd"] == str(chats.CHATS_DIR / folder) and folder.startswith("chat-")
    assert spawn["cwd"] in rig.trusted and spawn["model"] == "claude-opus-9"
    assert not spawn.get("sandbox") and not spawn.get("worktree")
    assert rig.page(launch)["group"] == {"kind": "chats", "name": ""}


@pytest.mark.parametrize("wrong", [{"prompt": ""}, {"effort": "medium"}, {"model": "x"}])
def test_a_chat_that_is_refused_has_the_folder_of_its_draft_at_most(rig, wrong):
    assert rig.start(key=CHATS_GROUP, **wrong)[0] == ""
    texts = [draft["text"] for draft in rig.core.drafts()]
    assert texts == (["do it"] if "prompt" not in wrong else [])
    rig.core.cli = ""
    assert rig.start("other words", key=CHATS_GROUP)[0] == ""
    folders = [str(chats.CHATS_DIR / name) for name in os.listdir(chats.CHATS_DIR)]
    assert sorted(folders) == sorted(draft["cwd"] for draft in rig.core.drafts())
    assert len(folders) == len(texts) + 1


def test_a_chats_folder_goes_with_its_start_and_no_other_does(rig, monkeypatch):
    chats.CHATS_DIR.mkdir()
    (chats.CHATS_DIR / "chat-other").mkdir()

    def raises(_cwd):
        raise OSError("no")

    monkeypatch.setattr(chats, "trust_chat_dir", raises)
    launch, form = rig.start("my words", key=CHATS_GROUP)
    assert launch == "" and form["prompt"] == "my words"
    assert os.listdir(chats.CHATS_DIR) == ["chat-other"] and form["unsaved"] == (webdrafts.NOT_WRITTEN, {})
    monkeypatch.setattr(chats, "trust_chat_dir", lambda _cwd: None)
    monkeypatch.setattr(rig.core.starter, "start_unparented", lambda *_a, **_kw: "refused")
    assert rig.start("my words", key=CHATS_GROUP)[1]["notice"][0] == "refused"
    [draft] = rig.core.drafts()  # which has one
    assert set(os.listdir(chats.CHATS_DIR)) == {"chat-other", os.path.basename(draft["cwd"])}
    monkeypatch.setattr(chats, "create_chat_dir", lambda: raises(""))
    assert rig.start("my words", key=CHATS_GROUP)[1]["notice"][0] == weblaunch.NO_CHAT_DIR


# -- a resume --------------------------------------------------------------------------------------------


@pytest.fixture
def old(rig, tmp_path):
    transcript = tmp_path / "old.jsonl"
    transcript.write_text("{}\n")
    one = Session("old", transcript, str(rig.work), "Old", mtime=1.0, created=1.0)
    rig.core.store._last_sessions = [one]
    rig.core.store._apply()
    return one


def test_a_plain_resume(rig, old):
    launch = rig.launcher.resume("old", "phone")
    cols, rows = startsession.DEFAULT_SIZE
    assert rig.core.asked == [
        {
            "t": "spawn", "kind": "agent", "cols": cols, "rows": rows, "cwd": str(rig.work),
            "provider": old.provider, "session": "old", "jsonl_path": str(old.jsonl_path),
        }
    ]  # fmt: skip
    page = rig.page(launch)
    assert (page["state"], page["session"], page["group"]["name"]) == ("starting", "old", "alpha")
    assert page["resumed"]
    old.resume_dir = "/elsewhere"
    rig.launcher.resume("old", "phone")
    assert rig.core.asked[1]["cwd"] == "/elsewhere"


@pytest.mark.parametrize("bypass", [True, False])
def test_a_sandboxed_session_comes_back_into_its_box(rig, old, bypass):
    rig.core.state.set_setting("sandbox_bypass_permissions", bypass)
    rig.core.state.set_sandboxed("old", True, "ab" * 16)
    rig.launcher.resume("old", "phone")
    [spawn] = rig.core.asked
    assert (spawn["sandbox"], spawn["sandbox_box"]) == (True, "ab" * 16)
    assert spawn["permission_mode"] == ("bypassPermissions" if bypass else "")
    assert rig.core.closed == []


@pytest.mark.parametrize("pending", [False, True])
def test_a_resume_that_gets_no_box_does_not_run(rig, old, pending):
    """At once, or once a worktree that was gone is there again: the box is made
    after it."""
    box = "ab" * 16
    rig.core.state.set_sandboxed("old", True, box)
    rig.core.boxes, rig.core.pending = False, pending
    launch = rig.launcher.resume("old", "phone")
    if pending:
        session = rig.core.last()
        session.sandboxed = True  # what was asked for
        rig.wait(3000)
        assert rig.page(launch)["state"] == "starting" and rig.core.closed == []
        session.launch_pending = session.sandboxed = False
        rig.wait(1000)
    assert len(rig.core.closed) == 1 and rig.core.sessions == {}
    page = rig.page(launch)
    assert (page["state"], page["text"], page["session"]) == ("failed", (weblaunch.NOT_RESUMED, {}), "old")
    assert rig.core.state.is_sandboxed("old") and rig.core.state.sandbox_box("old") == box
    assert not rig.core.clock.sources


def test_a_resume_is_looked_at(rig, old):
    launch = rig.launcher.resume("old", "phone")
    rig.now.s += weblaunch.SLOW_S
    assert rig.page(launch)["state"] == "starting"
    rig.now.s += weblaunch.SLOW_S
    page = rig.page(launch)
    assert (page["state"], page["slow"]) == ("starting", True)
    assert "draft" not in webpages.render_launch({**page, "remote_control": "on"}, "en")
    record = {"type": "bridge-session", "bridgeSessionId": "cse_0123456789ab"}
    old.jsonl_path.write_text(json.dumps(record) + "\n")
    assert rig.page(launch)["state"] == "starting"
    rig.core.ids.add("old")
    assert rig.page(launch)["state"] == "link"
    rig.core.ids.clear()
    rig.core.sessions.clear()
    page = rig.page(launch)
    assert (page["state"], page["text"], page["session"]) == ("failed", (weblaunch.IS_OVER, {}), "old")


def test_a_resume_that_is_refused(rig, old):
    rig.core.refusal = {"code": "refused", "msgid": ALREADY_RUNNING_MSGID, "args": {"pty": 1}}
    assert rig.launcher.resume("old", "phone") == ""
    rig.core.refusal = {"code": "refused", "msgid": HELD_BY_KEEPER_MSGID, "args": {}}
    page = rig.page(rig.launcher.resume("old", "phone"))
    assert (page["state"], page["text"]) == ("failed", (HELD_BY_KEEPER_MSGID, {}))


def test_a_session_the_store_lost_is_not_asked_for(rig, old):
    assert rig.launcher.resume("nobody", "phone") is None
    assert rig.core.asked == []


# -- a project ---------------------------------------------------------------------------------------------


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude" / "projects").mkdir(parents=True)
    (home / "dev" / "thing").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for name in list(os.environ):
        if name.startswith(("XDG_", "COLLINS_", "CLAUDE_")):
            monkeypatch.delenv(name)
    monkeypatch.setattr(sessions, "CLAUDE_PROJECTS_DIR", home / ".claude" / "projects")
    monkeypatch.setattr(chats, "CHATS_DIR", home / ".local" / "share" / "collins" / "chats")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    return home


def test_a_folder_is_a_project_by_its_real_path(rig, home):
    (home / "link").symlink_to("dev/thing")
    for typed in ("~/dev/thing", f" {home}/dev/thing/ ", f"{home}/dev/../dev//thing", "~/link"):
        assert weblaunch.project_path(typed, ()) == (str(home / "dev" / "thing"), None)
    assert rig.launcher.add_project({"path": "~/link"}) == ("thing", None)
    assert rig.core.state.get_virtual_projects()["thing"] == str(home / "dev" / "thing")
    assert str(home / "dev" / "thing") not in rig.trusted
    assert rig.launcher.add_project({"path": "~/link", "trust": "1"}) == ("thing", None)  # and again
    assert str(home / "dev" / "thing") in rig.trusted


def refused(rig, wrong):
    before, trusted = rig.core.state.get_virtual_projects(), set(rig.trusted)
    for said, paths in wrong.items():
        for path in paths:
            name, notice = rig.launcher.add_project({"path": str(path), "trust": "1"})
            assert (name, notice and notice[0]) == ("", said), path
    assert rig.core.state.get_virtual_projects() == before and rig.trusted == trusted


def test_what_is_no_project(rig, home):
    (home / "file").write_text("")
    for name, target in (("up", "/"), ("me", home), ("agent", home / ".claude" / "projects"), ("no", "gone")):
        (home / name).symlink_to(target)
    closed = home / "closed"
    closed.mkdir()
    closed.chmod(0)
    wrong = {
        weblaunch.NOT_ABSOLUTE: ["", "dev/thing", "./dev", "$HOME/dev", "~nobody-here/x"],
        weblaunch.NO_DIRECTORY: ["~/gone", "~/file", "~/no", "/a\0b", "/" + "x" * 5000],
        weblaunch.NOT_A_PROJECT: [
            "/", "//", "/..", "~", "~/", "~/dev/..", "~/.claude", "~/.claude/projects",
            "~/up", "~/me", "~/agent", home.parent,
        ],
    }  # fmt: skip
    if os.geteuid():
        wrong[weblaunch.NO_DIRECTORY].append("~/closed")
    refused(rig, wrong)
    closed.chmod(0o700)


def test_what_holds_our_own_files_is_no_project_nor_is_what_holds_that(rig, home, tmp_path):
    """A trust is every folder's below it: of a box's home, say, or of the key's."""
    share = home / ".local" / "share" / "collins"
    run = tmp_path / "run" / "collins"
    trees = [
        home / ".config" / "collins", share, home / ".cache" / "collins",
        home / ".local" / "state" / "collins", run,
    ]  # fmt: skip
    inside = [
        share / "sandbox" / ("ab" * 16) / "home", share / "chats" / "chat-x",
        share / rig.core.app_id / "web", run / rig.core.app_id / "sandbox",
    ]  # fmt: skip
    for tree in (*trees, *inside):
        tree.mkdir(parents=True, exist_ok=True)
    (home / "into").symlink_to(inside[0])
    above = [home / ".config", home / ".local", home / ".local" / "share", home / ".cache", tmp_path / "run"]
    refused(rig, {weblaunch.NOT_A_PROJECT: [*trees, *inside, *above, home / "into"]})
    for beside in (home / ".config" / "other", home / ".config" / "collins-notes", share.parent / "other"):
        beside.mkdir()
        assert rig.launcher.add_project({"path": str(beside)}) == (beside.name, None)


@pytest.mark.parametrize(
    "variable", ["COLLINS_SANDBOX_ROOT", "COLLINS_WEB_DIR", "COLLINS_UPLOADS_DIR", "COLLINS_PTY_STATE_DIR",
                 "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"]
)  # fmt: skip
def test_our_files_are_where_this_service_has_them(rig, home, tmp_path, monkeypatch, variable):
    moved = tmp_path / "moved" / "there"
    ours = moved / "collins" if variable.startswith("XDG_") else moved
    ours.mkdir(parents=True)
    assert rig.launcher.add_project({"path": str(moved)}) == ("there", None)
    monkeypatch.setenv(variable, str(moved))
    refused(rig, {weblaunch.NOT_A_PROJECT: [ours, moved, moved.parent]})


def test_a_folder_in_a_worktree_trusts_its_repository(rig, home):
    repository = home / "dev" / "thing"
    inside = repository / ".claude" / "worktrees" / "one"
    inside.mkdir(parents=True)
    name, wrong = rig.launcher.add_project({"path": str(inside), "trust": "1"})
    assert wrong is None and str(repository) in rig.trusted and str(inside) not in rig.trusted
    assert "trust" not in rig.launcher.form(("proj", name))["boxes"]
    # One that is ours all the same is not trusted by way of one in it that is not.
    ours = home / "dev" / "web"
    other = ours / ".claude" / "worktrees" / "one"
    other.mkdir(parents=True)
    (ours / "own").mkdir()
    rig.launcher._core.app_id, mine = "x", weblaunch.own_trees
    weblaunch_trees = lambda app_id: mine(app_id) | {str(ours / "own")}  # noqa: E731
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(weblaunch, "own_trees", weblaunch_trees)
        refused(rig, {weblaunch.NOT_A_PROJECT: [other]})
        assert rig.launcher.add_project({"path": str(other)})[1] is None  # not trusted, it may be added


def test_an_archived_project_is_not_added_out_of_sight(rig, home):
    rig.core.state.set_project_archived("thing", True)
    assert rig.launcher.add_project({"path": "~/dev/thing"}) == ("", (weblaunch.ARCHIVED, {}))


@pytest.mark.parametrize("where", ["", ".config"])
def test_a_form_trusts_nothing_that_holds_our_own_files(rig, home, where):
    """A window's own project can be the home folder. A trust of it is one of
    everything below it (`Add project` has the same rule)."""
    cwd = home / where
    cwd.mkdir(exist_ok=True)
    (cwd / ".git").mkdir()
    rig.core.store.add_project(str(cwd))
    key = ("proj", cwd.name)
    trusted = set(rig.trusted)
    form = rig.launcher.form(key)
    assert set(form["boxes"]) == {"sandboxed", "worktree"} and form["untrusted"] == weblaunch.TRUST_ELSEWHERE
    launch, form = rig.start("my words", key, trust="1")
    assert launch == "" and form["notice"] == (weblaunch.TRUST_ELSEWHERE, {})
    assert form["prompt"] == "my words" and "trust" not in form["boxes"]
    assert rig.trusted == trusted and rig.core.asked == []
    rig.trusted.add(str(cwd))  # in a window, since
    assert rig.launcher.form(key)["untrusted"] == "" and rig.start("my words", key)[0]


# -- a draft in the form, and started (§3.8a) ---------------------------------------------------------------


def drafted(rig, text="my words", key=ALPHA, **kw):
    """A draft as a window writes it: its id."""
    draft = newchat.new_draft_id()
    fields = {"cwd": str(rig.work), "provider": "claude", "worktree": None, "layout": None, "created": 5.0}
    rig.core.state.set_new_chat_draft(draft, newchat.draft_record(text=text, **{**fields, **kw}))
    return draft


def sent(form, **fields):
    """The fields of a *form* that is posted as it is, with *fields* over it."""
    ticked = {name: "1" for name, on in form["boxes"].items() if on}
    touched = {f"{slot}_touched": "1" if on else "" for slot, on in form["touched"].items()}
    names = ("prompt", "model", "effort", "draft", "base", "once")
    kept = {name: form[name] for name in names}
    return {**kept, "boxes": " ".join(form["boxes"]), **touched, **ticked, **fields}


def test_a_draft_in_the_form(rig):
    (rig.work / ".git").mkdir()
    rig.core.state.set_project_worktree("alpha", True)
    draft = drafted(rig, model="claude-opus-9", effort="max", sandbox=True)
    form = rig.launcher.form(ALPHA, draft=draft)
    assert (form["prompt"], form["model"], form["effort"]) == ("my words", "claude-opus-9", "max")
    assert form["boxes"] == {"sandboxed": True, "worktree": True}
    assert form["touched"] == {"sandbox": True, "worktree": False} and form["notice"] is None
    assert (form["draft"], form["base"]) == (draft, newchat.draft_fingerprint(rig.core.drafts()[0]))
    assert rig.launcher.form(ALPHA)["draft"] == rig.launcher.form(ALPHA)["base"] == ""
    # As the window's screen shows it: a choice of its own, or the project's.
    rig.core.state.set_project_worktree("alpha", False)
    rig.core.state.set_project_sandbox("alpha", False)
    assert rig.launcher.form(ALPHA, draft=draft)["boxes"] == {"sandboxed": True, "worktree": False}


@pytest.mark.parametrize("key, draft", [(ALPHA, "draft-none"), (CHATS_GROUP, None), (ALPHA, "nonsense")])
def test_a_draft_that_is_not_there(rig, key, draft):
    form = rig.launcher.form(key, draft=draft or drafted(rig))
    assert form["notice"] == (weblaunch.DRAFT_GONE, {})
    assert (form["prompt"], form["draft"], form["base"]) == ("", "", "")


def test_a_draft_is_its_own_folders(rig, tmp_path):
    """Two projects can have one name, and a draft is of the one it was written in."""
    other = tmp_path / "else" / "alpha"
    (other / ".git").mkdir(parents=True)
    draft = drafted(rig, cwd=str(other))
    form = rig.launcher.form(ALPHA, draft=draft)
    assert set(form["boxes"]) == {"sandboxed", "worktree", "trust"}
    saved, _form = rig.launcher.save_form(ALPHA, sent(form, prompt="more words"))
    assert saved.draft == draft and rig.core.drafts()[0]["cwd"] == str(other)
    form = rig.launcher.form(ALPHA, draft=draft)
    assert rig.launcher.start(ALPHA, "phone", sent(form, trust="1"))[0]
    assert rig.core.asked[0]["cwd"] == str(other) and rig.trusted == {str(rig.work), str(other)}


def test_a_started_draft_is_gone(rig):
    draft = drafted(rig)
    form = rig.launcher.form(ALPHA, draft=draft)
    # With a change that was not saved: it is the form that is started.
    launch, _form = rig.launcher.start(ALPHA, "phone", sent(form, prompt="my last words"))
    assert launch and rig.core.drafts() == []
    rig.core.last().box = True
    rig.wait(2000)
    assert rig.core.last().typed == ["my last words"]
    # The same form again is that launch, whatever it says of a draft.
    again = sent(form, prompt="my last words", draft="", base="other")
    assert rig.launcher.start(ALPHA, "phone", again) == (launch, None) and len(rig.core.asked) == 1


def test_a_started_draft_that_somebody_wrote_since_stays(rig):
    draft = drafted(rig)
    form = rig.launcher.form(ALPHA, draft=draft)
    theirs = newchat.draft_record(str(rig.work), "claude", "theirs", None, None, 5.0)
    rig.core.state.set_new_chat_draft(draft, theirs)
    assert rig.launcher.start(ALPHA, "phone", sent(form))[0]
    assert rig.core.drafts() == [theirs]


def test_a_draft_that_was_started_elsewhere_starts_nothing(rig):
    draft = drafted(rig)
    form = rig.launcher.form(ALPHA, draft=draft)
    rig.core.state.remove_new_chat_draft(draft)
    launch, again = rig.launcher.start(ALPHA, "phone", sent(form))
    assert launch == "" and again["notice"] == (weblaunch.NOT_ITS_DRAFT, {}) and rig.core.asked == []
    assert again["prompt"] == "my words" and again["draft"] not in ("", draft) and again["unsaved"] is None
    [kept] = rig.core.drafts()
    assert kept["text"] == "my words" and kept["web"] is True
    assert rig.launcher.start(ALPHA, "phone", sent(again))[0] and rig.core.drafts() == []


@pytest.mark.parametrize("had", [False, True])
@pytest.mark.parametrize(
    "why, fields",
    [
        (weblaunch.NO_SUCH_EFFORT, {"effort": "extreme", "model": "claude-opus-9"}),
        (weblaunch.NO_SUCH_MODEL, {"model": "claude-opus-7", "effort": "high"}),
        (weblaunch.NOT_TRUSTED, {}),
        (startsession.NO_CLI, {}),
        (weblaunch.BROKEN, {}),
    ],
)
def test_a_form_that_comes_back_is_saved(rig, monkeypatch, why, fields, had):
    if why == weblaunch.NOT_TRUSTED:
        rig.trusted.clear()
    if why == startsession.NO_CLI:
        rig.core.cli = ""
    if why == weblaunch.BROKEN:
        monkeypatch.setattr(rig.core, "_session_starter", lambda: 1 / 0)
    draft = drafted(rig, "before") if had else ""
    form = sent(rig.launcher.form(ALPHA, draft=draft), prompt="my <words>", sandbox_touched="1", **fields)
    launch, again = rig.launcher.start(ALPHA, "phone", form)
    assert launch == "" and again["notice"][0].startswith(why.partition("{")[0]) and again["unsaved"] is None
    [kept] = rig.core.drafts()
    assert kept["text"] == again["prompt"] == "my <words>"
    assert kept["web"] is True and kept["sandbox"] is False
    assert kept.get("model", "") == ("claude-opus-9" if why == weblaunch.NO_SUCH_EFFORT else "")
    assert kept.get("effort", "") == ("high" if why == weblaunch.NO_SUCH_MODEL else "")
    [(there, _record)] = rig.core.state.get_new_chat_drafts().items()
    assert again["draft"] == there == (draft or there) and again["base"] == newchat.draft_fingerprint(kept)


def test_a_form_that_comes_back_and_cannot_be_saved_says_so(rig, monkeypatch):
    draft = drafted(rig, "before")
    form = sent(rig.launcher.form(ALPHA, draft=draft), prompt="w" * (weblaunch.PROMPT_MAX + 1))
    _launch, again = rig.launcher.start(ALPHA, "phone", form)
    assert again["notice"][0] == again["unsaved"][0] == weblaunch.LONG_PROMPT
    assert again["prompt"] == form["prompt"] and again["draft"] == draft
    assert [kept["text"] for kept in rig.core.drafts()] == ["before"]
    monkeypatch.setattr(rig.core.state, "save", lambda: 1 / 0)
    _launch, again = rig.launcher.start(ALPHA, "phone", {**form, "prompt": "my words", "effort": "extreme"})
    assert again["unsaved"] == (webdrafts.NOT_WRITTEN, {}) and again["prompt"] == "my words"
    assert [kept["text"] for kept in rig.core.drafts()] == ["before"]


@pytest.mark.parametrize("touched", [False, True])
def test_a_box_is_a_choice_once_it_was_touched(rig, touched):
    """With no script the form can only tell by a box that is not at its default."""
    form = rig.launcher.form(ALPHA)
    fields = sent(form, prompt="x", **({"sandbox_touched": "1"} if touched else {}))
    rig.launcher.save_form(ALPHA, fields)
    assert rig.core.drafts()[0].get("sandbox") is (False if touched else None)
    rig.launcher.save_form(ALPHA, sent(form, prompt="y", sandboxed="1"))
    assert rig.core.drafts()[1]["sandbox"] is True


def test_a_save_of_the_script(rig):
    body = {"text": "a\r\nb \ud800", "model": "claude-opus-9", "effort": "max", "worktree": None,
            "sandbox": True, "draft": "", "base": "", "page": "ab", "seq": 1}  # fmt: skip
    saved = rig.launcher.save(ALPHA, body, "phone")
    [record] = rig.core.drafts()
    assert record["text"] == "a\nb ?" and (record["model"], record["effort"]) == ("claude-opus-9", "max")
    assert record["sandbox"] is True and "worktree" not in record and record["cwd"] == str(rig.work)
    later = rig.launcher.save(ALPHA, {**body, "text": "c", "seq": 2}, "phone")
    assert (later.draft, later.copied) == (saved.draft, "")
    assert rig.launcher.save(ALPHA, {**body, "text": "b", "seq": 1}, "phone").stale


@pytest.mark.parametrize(
    "wrong",
    [
        {"text": None}, {"text": 5}, {"model": ["x"]}, {"draft": "nonsense"}, {"draft": 3}, {"base": {}},
        {"worktree": "yes"}, {"sandbox": 1}, {"seq": "1"}, {"seq": True}, {"seq": 1.5}, {"page": "x" * 300},
        {"model": "claude-opus-7"}, {"effort": "extreme"}, {"model": "claude-haiku-9", "effort": "low"},
        {"text": "w" * (weblaunch.PROMPT_MAX + 1)}, {"draft": "beta's"},
    ],
)  # fmt: skip
def test_a_save_that_is_wrong_keeps_nothing(rig, wrong):
    if wrong.get("draft") == "beta's":  # a draft of another project
        wrong = {"draft": drafted(rig, "theirs", cwd="/w/beta")}
    before = rig.core.drafts()
    with pytest.raises(webdrafts.Unsaved) as refused:
        rig.launcher.save(ALPHA, {"text": "x", "page": "ab", "seq": 1, **wrong}, "phone")
    assert refused.value.status == 400 and rig.core.drafts() == before


def test_white_space_around_a_text_does_not_count(rig):
    text = " " * 100 + "w" * weblaunch.PROMPT_MAX
    rig.launcher.save(ALPHA, {"text": text}, "phone")
    assert rig.core.drafts()[0]["text"] == text


def test_a_chats_draft_starts_in_its_own_folder(rig, monkeypatch):
    trusted = []
    monkeypatch.setattr(chats, "trust_chat_dir", trusted.append)
    saved = rig.launcher.save(CHATS_GROUP, {"text": "hello", "page": "ab", "seq": 1}, "phone")
    cwd = rig.core.drafts()[0]["cwd"]
    os.rmdir(cwd)  # swept, as an empty one is
    form = rig.launcher.form(CHATS_GROUP, draft=saved.draft)
    assert form["prompt"] == "hello" and form["boxes"] == {}
    assert rig.launcher.start(CHATS_GROUP, "phone", sent(form))[0]
    assert rig.core.asked[0]["cwd"] == cwd and os.path.isdir(cwd) and trusted == [cwd, cwd]
    assert rig.core.drafts() == []
    # One a window made. The folder that all share is nobody's to start in.
    shared = str(chats.fallback_chat_dir())
    form = rig.launcher.form(CHATS_GROUP, draft=drafted(rig, "theirs", cwd=shared))
    assert form["prompt"] == "theirs" and rig.launcher.start(CHATS_GROUP, "phone", sent(form))[0]
    assert rig.core.asked[-1]["cwd"] not in (cwd, shared)


@pytest.mark.parametrize("own, default", [(True, False), (False, True)])
def test_a_drafts_choice_of_a_box_the_form_did_not_have_yet(rig, monkeypatch, own, default):
    """The probe lands between the two, as in the window."""
    rig.core.state.set_project_sandbox("alpha", default)
    draft = drafted(rig, sandbox=own)
    with monkeypatch.context() as patch:
        patch.setattr(sandboxplan, "probe_reason", lambda: None)
        form = rig.launcher.form(ALPHA, draft=draft)
    assert "sandboxed" not in form["boxes"]
    saved = rig.launcher.save(ALPHA, {"text": "x", "draft": draft, "base": form["base"]}, "phone")
    assert rig.core.drafts()[0]["sandbox"] is own
    assert rig.launcher.start(ALPHA, "phone", sent(form, prompt="x", base=saved.base))[0]
    assert bool(rig.core.asked[0].get("sandbox")) is own
