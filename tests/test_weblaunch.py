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

from collins import chats, claudemodels, newchat, sandboxplan, trust
from collins.api.protocol import ALREADY_RUNNING_MSGID
from collins.models import CHATS_GROUP
from collins.providers import ClaudeProvider
from collins.remotelink import LinkCache
from collins.service import startsession, weblaunch
from collins.service.core import HELD_BY_KEEPER_MSGID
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

    def __init__(self, app_state) -> None:
        self.state = app_state.AppState(migrate=True, device=False)
        self.store = SessionStore(self.state)
        self.ids: set[str] = set()
        self.feed = StoreFeed(self.store, self.state, lambda: self.ids)
        self.sessions: dict[int, SimpleNamespace] = {}
        self.asked: list[dict] = []
        self.refusal: dict | None = None
        self.cli = "/bin/claude"
        self.boxes = True  # one can be made
        self.clock = Clock()
        self.starter = SessionStarter(self, self.clock.timeout_add, self.clock.source_remove)

    def ask(self, message):
        assert message["t"] == "spawn"
        self.asked.append(message)
        if self.refusal is not None:
            return {"ok": False, **self.refusal}
        session = FakeSession(message["cwd"])
        session.transcript_path = None
        session.sandboxed = bool(message.get("sandbox")) and self.boxes
        session.provider = SimpleNamespace(transcript_for_id=lambda _cwd, _id: None)
        pty = 100 + len(self.asked)
        self.sessions[pty] = SimpleNamespace(
            pty_id=pty, session=session, pty=lambda: SimpleNamespace(exit_status=3), cli_ever_ran=False
        )
        return {"ok": True, "pty": pty}

    def show_pty(self, *_args):
        raise AssertionError("no session asked for this one")

    def cli_found(self):
        return self.cli

    def _get_setting(self, key):
        return self.state.get_setting(key)

    def _session_starter(self):
        return self.starter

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
    monkeypatch.setattr(claudemodels, "cli_default_model", lambda cwd=None: "claude-opus-9")
    monkeypatch.setattr(claudemodels, "cli_default_effort", lambda cwd=None, model=None: "high")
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
    monkeypatch.setattr(claudemodels, "cli_default_model", lambda cwd=None: f"model-of {cwd}")
    levels = {None: "nothing", "claude-opus-9": "max", "claude-opus-8": "bogus"}
    monkeypatch.setattr(
        claudemodels, "cli_default_effort",
        lambda cwd=None, model=None: levels.get(model, "low") if cwd == str(rig.work) else "",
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
    assert rig.core.drafts() == []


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
        current_model=lambda: "", current_effort=lambda: "",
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


def test_a_box_that_could_not_be_made_is_said(rig):
    """The service then starts the session without one, and says so where only
    a window sees it."""
    assert not rig.page(started(rig, sandboxed="1"))["unboxed"]
    rig.core.sessions.clear()
    rig.wait(2000)
    rig.core.boxes = False
    assert not rig.page(started(rig, "none asked for"))["unboxed"]
    rig.core.sessions.clear()
    rig.wait(2000)
    assert rig.page(started(rig, "one asked for", sandboxed="1"))["unboxed"]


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
    assert (page["state"], page["kept"]) == ("failed", False)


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
def test_a_chat_that_is_refused_has_no_folder(rig, wrong):
    assert rig.start(key=CHATS_GROUP, **wrong)[0] == "" and not chats.CHATS_DIR.exists()
    rig.core.cli = ""
    assert rig.start(key=CHATS_GROUP)[0] == "" and not chats.CHATS_DIR.exists()


def test_a_chats_folder_goes_with_its_start_and_no_other_does(rig, monkeypatch):
    chats.CHATS_DIR.mkdir()
    (chats.CHATS_DIR / "chat-other").mkdir()

    def raises(_cwd):
        raise OSError("no")

    monkeypatch.setattr(chats, "trust_chat_dir", raises)
    launch, form = rig.start("my words", key=CHATS_GROUP)
    assert launch == "" and form["prompt"] == "my words"
    assert os.listdir(chats.CHATS_DIR) == ["chat-other"]
    monkeypatch.setattr(chats, "trust_chat_dir", lambda _cwd: None)
    monkeypatch.setattr(rig.core.starter, "start_unparented", lambda *_a, **_kw: "refused")
    assert rig.start("my words", key=CHATS_GROUP)[1]["notice"][0] == "refused"
    assert os.listdir(chats.CHATS_DIR) == ["chat-other"]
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
    assert (page["state"], page["session"], page["group"]["name"]) == ("running", "old", "alpha")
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
    rig.core.boxes = False
    assert rig.page(rig.launcher.resume("old", "phone"))["unboxed"]


def test_a_resume_that_is_refused(rig, old):
    rig.core.refusal = {"code": "refused", "msgid": ALREADY_RUNNING_MSGID, "args": {"pty": 1}}
    assert rig.launcher.resume("old", "phone") == ""
    rig.core.refusal = {"code": "refused", "msgid": HELD_BY_KEEPER_MSGID, "args": {}}
    page = rig.page(rig.launcher.resume("old", "phone"))
    assert (page["state"], page["text"]) == ("failed", (HELD_BY_KEEPER_MSGID, {}))


# -- a project ---------------------------------------------------------------------------------------------


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude" / "projects").mkdir(parents=True)
    (home / "dev" / "thing").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return home


def test_a_folder_is_a_project_by_its_real_path(rig, home):
    (home / "link").symlink_to("dev/thing")
    for typed in ("~/dev/thing", f" {home}/dev/thing/ ", f"{home}/dev/../dev//thing", "~/link"):
        assert weblaunch.project_path(typed) == (str(home / "dev" / "thing"), None)
    assert rig.launcher.add_project({"path": "~/link"}) == ("thing", None)
    assert rig.core.state.get_virtual_projects()["thing"] == str(home / "dev" / "thing")
    assert str(home / "dev" / "thing") not in rig.trusted
    assert rig.launcher.add_project({"path": "~/link", "trust": "1"}) == ("thing", None)  # and again
    assert str(home / "dev" / "thing") in rig.trusted


def test_what_is_no_project(rig, home, tmp_path):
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
            "~/up", "~/me", "~/agent",
        ],
    }  # fmt: skip
    if os.geteuid():
        wrong[weblaunch.NO_DIRECTORY].append("~/closed")
    before = rig.core.state.get_virtual_projects()
    for said, paths in wrong.items():
        for path in paths:
            name, notice = rig.launcher.add_project({"path": path, "trust": "1"})
            assert (name, notice and notice[0]) == ("", said), path
    closed.chmod(0o700)
    assert rig.core.state.get_virtual_projects() == before and rig.trusted == {str(rig.work)}


def test_an_archived_project_is_not_added_out_of_sight(rig, home):
    rig.core.state.set_project_archived("thing", True)
    assert rig.launcher.add_project({"path": "~/dev/thing"}) == ("", (weblaunch.ARCHIVED, {}))
