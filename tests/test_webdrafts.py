# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""New-session drafts with two writers (`collins/service/webdrafts.py`): where
the text of every save from the web goes, what a window's write of the same draft
keeps, and that none of it is ever lost without a copy. Over a real `AppState`,
and for the windows' writes a real `ServiceCore` and a client of it. The form and
Start are tests/test_weblaunch.py's, the routes tests/test_web_routes.py's."""

import itertools
import json
import os
from types import SimpleNamespace

import pytest

from collins import chats, newchat, panelhistory
from collins.models import CHATS_GROUP
from collins.service import webdrafts
from collins.service.webdrafts import Body, Desk, Saved, Unsaved

ALPHA = ("proj", "alpha")
PHONE, TABLET = "phone", "tablet"


@pytest.fixture
def rig(app_state, tmp_path, monkeypatch):
    """A `Desk` over a state on disk, and a page's saves as its script sends
    them: `page.save(text)` takes the reply over, as the script does."""
    monkeypatch.setattr(chats, "CHATS_DIR", tmp_path / "chats")
    trusted = []
    monkeypatch.setattr(chats, "trust_chat_dir", trusted.append)
    state = app_state.AppState(migrate=True, device=False)
    now = SimpleNamespace(s=0.0)
    copies = webdrafts.Copies()
    work = tmp_path / "alpha"
    work.mkdir()

    def desk():
        return Desk(state, lambda _key: str(work), lambda: now.s, here.copies)

    here = SimpleNamespace(
        state=state, copies=copies, now=now, work=str(work), trusted=trusted, restart=lambda: None,
        drafts=state.get_new_chat_drafts,
        texts=lambda: sorted(record["text"] for record in state.get_new_chat_drafts().values()),
    )  # fmt: skip

    def restart():
        """What the service keeps in memory is gone."""
        here.copies.clear()
        here.desk = desk()

    def window(draft_id, text, **kw):
        """What a window writes, the service's hook left out."""
        fields = {"cwd": str(work), "provider": "claude", "worktree": None, "layout": None, "created": 7.0}
        state.set_new_chat_draft(draft_id, newchat.draft_record(text=text, **{**fields, **kw}))
        return draft_id

    here.restart, here.window = restart, window
    restart()
    words = itertools.count()  # each form that is served has its own

    def page(draft="", key=ALPHA, device=PHONE, word=None):
        return Page(here, draft, key, device, word or f"w{next(words)}")

    here.page = page
    return here


class Page:
    """A form on a phone, over the draft it was opened with."""

    def __init__(self, rig, draft, key, device, word):
        self.rig, self.key, self.device, self.word = rig, key, device, word
        record = rig.state.get_new_chat_draft(draft) if draft else None
        self.draft = draft
        self.base = newchat.draft_fingerprint(record) if record else ""
        self.seq = 0

    def send(self, text, **kw):
        """One request, with what the page knows as it is sent; its reply."""
        self.seq += 1
        body = Body(text, draft=self.draft, base=self.base, **kw)
        return self.rig.desk.save(self.key, body, self.device, self.word, self.seq)

    def hear(self, saved):
        if not saved.stale:
            self.draft, self.base = saved.draft, saved.base
        return saved

    def save(self, text, **kw):
        return self.hear(self.send(text, **kw))


# -- the record --------------------------------------------------------------------------------


def test_the_record_is_the_windows_with_the_mark(rig):
    saved = rig.page().save("fix it")
    record = rig.drafts()[saved.draft]
    created = record["created"]
    assert record == {**newchat.draft_record(rig.work, "claude", "fix it", None, None, created), "web": True}
    assert set(record) == {"cwd", "provider", "text", "created", "web"} and created > 1
    choices = {"model": "claude-opus-9", "effort": "high", "worktree": True, "sandbox": False}
    rig.page(saved.draft).save("fix it", **choices)
    assert rig.drafts()[saved.draft] == {
        **newchat.draft_record(
            rig.work, "claude", "fix it", True, None, created, "claude-opus-9", "high", sandbox=False
        ),
        "web": True,
    }


def test_what_is_not_a_persons_to_edit_stays(rig):
    draft = rig.window("draft-a", "old", layout={"mode": "bottom"}, cwd="/else/alpha", worktree=True)
    before = rig.drafts()[draft]
    rig.page(draft).save("new")  # its worktree box is not on this form
    assert rig.drafts()[draft] == {**before, "text": "new", "web": True}


# -- the decision, row by row ------------------------------------------------------------------


def test_nothing_makes_nothing(rig):
    assert rig.page().save(" \n") == Saved()
    assert Saved().reply() == {"draft": "", "removed": True} and rig.drafts() == {}


def test_new_then_applied_then_removed(rig):
    page = rig.page()
    first = page.save("one")
    base = newchat.draft_fingerprint(rig.drafts()[first.draft])
    assert first.reply() == {"draft": first.draft, "base": base}
    second = page.save("one two")
    assert second.draft == first.draft and second.base != first.base and not second.copied
    assert rig.texts() == ["one two"]
    panelhistory.save(first.draft, "a shell's")
    assert page.save("") == Saved() and rig.drafts() == {}
    assert panelhistory.load(first.draft) in (None, "")
    third = page.save("again")
    assert third.draft != first.draft and not third.copied and rig.texts() == ["again"]


def test_the_same_writes_nothing_and_leaves_the_mark_as_it_is(rig):
    draft = rig.window("draft-a", "as it is")
    page = rig.page(draft)
    page.base = "of another day"
    saves = []
    rig.state.on_saved = lambda *_a: saves.append(1)
    saved = page.save("as it is")
    assert (saved.draft, saved.copied) == (draft, "") and saves == []
    assert "web" not in rig.drafts()[draft]


def test_a_windows_terminals_are_not_taken_away(rig):
    draft = rig.window("draft-a", "text", layout={"mode": "right"})
    saved = rig.page(draft).save("")
    record = rig.drafts()[draft]
    assert saved.draft == draft and record["text"] == "" and record["layout"] == {"mode": "right"}


@pytest.mark.parametrize("gone", [False, True])
def test_a_draft_somebody_else_wrote_since(rig, gone):
    draft = rig.window("draft-a", "ours", cwd="/else/alpha")
    page = rig.page(draft)
    if gone:
        rig.state.remove_new_chat_draft(draft)
    else:
        rig.window(draft, "theirs", cwd="/else/alpha")
    saved = page.save("ours, and more")
    assert saved.copied == ("gone" if gone else "changed") and saved.reply()["copied"] == saved.copied
    made = rig.drafts()[saved.draft]
    assert saved.draft != draft and made["text"] == "ours, and more" and made["web"] is True
    assert made["cwd"] == (rig.work if gone else "/else/alpha") and "layout" not in made
    assert rig.texts() == (["ours, and more"] if gone else ["ours, and more", "theirs"])
    # It goes on there.
    assert page.save("ours, and more still").draft == saved.draft and page.draft == saved.draft


def test_emptied_over_somebody_elses_text(rig):
    draft = rig.window("draft-a", "ours")
    page = rig.page(draft)
    rig.window(draft, "theirs")
    assert page.save("") == Saved() and rig.texts() == ["theirs"]


# -- the page memory ---------------------------------------------------------------------------


def test_a_pages_two_saves_cross(rig):
    """The one sent as the page is hidden, beside one in flight: each was sent
    before the page heard of the other, and either is handled first."""
    page = rig.page()
    early, late = page.send("one"), page.send("one two")
    assert early.draft == late.draft and not late.copied and rig.texts() == ["one two"]
    draft, base = late.draft, late.base
    page.seq += 2
    three, th = (Body(text, draft=draft, base=base) for text in ("one two three", "one two th"))
    later = rig.desk.save(ALPHA, three, PHONE, page.word, page.seq)
    overtaken = rig.desk.save(ALPHA, th, PHONE, page.word, page.seq - 1)
    assert overtaken.reply() == {"draft": draft, "base": later.base, "stale": True}
    assert rig.texts() == ["one two three"]


def test_an_overtaken_save_of_a_draft_that_is_gone(rig):
    page = rig.page()
    draft = page.save("one").draft
    rig.state.remove_new_chat_draft(draft)
    page.seq = 0
    assert page.send("o").reply() == {"draft": draft, "base": "", "stale": True} and rig.drafts() == {}


def test_a_reply_that_was_lost(rig):
    page = rig.page()
    first = page.send("one")
    assert page.send("one two").draft == first.draft and rig.texts() == ["one two"]
    # The service was started again: `base` alone decides, and makes a copy.
    rig.restart()
    page.draft, page.base = first.draft, first.base
    assert page.save("one two three").copied == "changed"
    assert rig.texts() == ["one two", "one two three"]


def test_two_pages_are_two_writers(rig):
    draft = rig.page().save("start").draft
    for number, device in enumerate((TABLET, PHONE)):
        mine, other = rig.page(draft), rig.page(draft, device=device)
        assert mine.save(f"mine {number}").draft == draft
        copied = other.save(f"other {number}")
        assert copied.copied == "changed" and rig.drafts()[draft]["text"] == f"mine {number}"
        assert rig.drafts()[copied.draft]["text"] == f"other {number}"


def test_the_pages_remembered_are_bounded(rig):
    for number in range(webdrafts.PAGES_MAX + 5):
        rig.page(word=f"p{number}").save("")
    assert len(rig.desk._pages) == webdrafts.PAGES_MAX
    assert (PHONE, ALPHA, "p0") not in rig.desk._pages


def test_a_form_with_no_script_has_no_memory(rig):
    first = rig.desk.save(ALPHA, Body("one"))
    again = rig.desk.save(ALPHA, Body("two", draft=first.draft, base=first.base))
    assert again.draft == first.draft and not rig.desk._pages
    assert rig.desk.save(ALPHA, Body("three", draft=first.draft, base=first.base)).copied == "changed"


# -- limits, and a disk that is full -------------------------------------------------------------


def test_too_many_drafts(rig):
    draft = rig.window("draft-a", "ours")
    page = rig.page(draft)
    for number in range(webdrafts.GROUP_DRAFTS_MAX - 1):
        rig.window(f"draft-w{number}", "a window's")
    with pytest.raises(Unsaved) as refused:
        rig.page().save("one more")
    assert refused.value.status == 409 and refused.value.notice == (webdrafts.TOO_MANY, {})
    assert rig.page().save("") == Saved()
    assert page.save("ours still").draft == draft  # which is none made
    rig.window(draft, "theirs")
    assert page.save("a copy").copied == "changed"
    # Of another project, until there are too many in all.
    for _ in range(webdrafts.DRAFTS_MAX - len(rig.drafts())):
        assert rig.desk._make(("proj", "beta"), {"cwd": "/w/beta"}, Body("x"), "changed").draft
    with pytest.raises(Unsaved):
        rig.desk.save(("proj", "gamma"), Body("new"))
    for number in range(webdrafts.COPIES_MAX - len(rig.drafts()) - 1):
        rig.state.new_chat_drafts[f"draft-x{number}"] = {**rig.drafts()[draft], "cwd": "/w/b"}
    rig.window(page.draft, "theirs again")
    assert page.save("the last copy").copied == "changed" and len(rig.drafts()) == webdrafts.COPIES_MAX
    rig.window(page.draft, "and again")
    with pytest.raises(Unsaved) as refused:
        page.save("one copy too many")
    assert refused.value.status == 409


def test_saves_come_ten_at_once_and_two_a_second(rig):
    assert [rig.desk.may_save(PHONE) for _ in range(12)] == [True] * 10 + [False] * 2
    assert rig.desk.may_save(TABLET)
    rig.now.s += 1
    assert [rig.desk.may_save(PHONE) for _ in range(3)] == [True, True, False]


@pytest.mark.parametrize("had", [False, True])
def test_a_write_that_fails_changes_nothing(rig, monkeypatch, had):
    page = rig.page(rig.window("draft-a", "before") if had else "")
    before = dict(rig.drafts())
    save = rig.state.save
    monkeypatch.setattr(rig.state, "save", lambda: 1 / 0)
    with pytest.raises(Unsaved) as failed:
        page.save("after")
    assert failed.value.status == 500 and rig.drafts() == before
    with pytest.raises(Unsaved):
        page.save("") if had else page.save("after")
    assert rig.drafts() == before
    monkeypatch.setattr(rig.state, "save", save)
    saved = page.save("after")  # that same one
    assert not saved.copied and rig.texts() == ["after"]


# -- a group's drafts --------------------------------------------------------------------------


def test_a_groups_drafts_the_newest_first(rig, tmp_path):
    chat = str(tmp_path / "chats" / "2026-01-01" / "x")
    rig.window("draft-a", "first", created=1.0)
    rig.window("draft-b", "second", created=2.0, cwd="/else/alpha")
    rig.window("draft-c", "beta's", created=3.0, cwd="/w/beta")
    rig.window("draft-d", "a chat", created=4.0, cwd=chat)
    assert list(rig.desk.of(ALPHA)) == ["draft-b", "draft-a"]
    assert list(rig.desk.of(CHATS_GROUP)) == ["draft-d"]
    assert rig.desk.get("draft-c") and rig.desk.get("draft-c", ALPHA) is None
    assert rig.desk.get("") is None and rig.desk.get("draft-none") is None


def test_a_chats_draft_has_a_folder_of_its_own(rig):
    page = rig.page(key=CHATS_GROUP)
    first = page.save("hello")
    cwd = rig.drafts()[first.draft]["cwd"]
    assert os.path.isdir(cwd) and chats.is_chat_cwd(cwd) and rig.trusted == [cwd]
    page.save("hello there")
    assert rig.drafts()[first.draft]["cwd"] == cwd and rig.trusted == [cwd]
    rig.window(first.draft, "theirs", cwd=cwd)
    saved = page.save("mine")
    copied = rig.drafts()[saved.draft]["cwd"]
    assert copied != cwd and os.path.isdir(copied) and rig.trusted == [cwd, copied]
    page.save("")
    assert os.path.isdir(copied)  # the sweep's


def test_a_first_write_that_fails_leaves_no_folder(rig, monkeypatch):
    monkeypatch.setattr(rig.state, "save", lambda: 1 / 0)
    with pytest.raises(Unsaved):
        rig.page(key=CHATS_GROUP).save("hello")
    assert [names for _at, names, _files in os.walk(chats.CHATS_DIR) if names and not rig.trusted] == []
    assert not os.path.exists(rig.trusted[0]) and rig.drafts() == {}
    monkeypatch.setattr(chats, "create_chat_dir", lambda: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(Unsaved) as failed:
        rig.page(key=CHATS_GROUP).save("hello")
    assert failed.value.status == 500


def test_a_project_with_no_folder(rig):
    rig.desk._folder = lambda _key: ""
    with pytest.raises(Unsaved) as refused:
        rig.page().save("hello")
    assert refused.value.notice == (webdrafts.NO_FOLDER, {}) and rig.drafts() == {}


def test_delete_takes_away_only_what_was_seen(rig):
    draft = rig.window("draft-a", "seen")
    base = newchat.draft_fingerprint(rig.drafts()[draft])
    rig.window(draft, "since")
    assert rig.desk.remove(draft, base) is False and rig.desk.remove(draft, "") is False
    assert rig.texts() == ["since"]
    assert rig.desk.remove(draft, newchat.draft_fingerprint(rig.drafts()[draft])) and rig.drafts() == {}
    assert rig.desk.remove(draft, base)  # gone already


# -- a window's write of the same draft ---------------------------------------------------------


@pytest.fixture
def service(rig, app_state, projects_dir, tmp_path, monkeypatch):
    """The `rig`'s state behind a service, and a client that writes it as a
    window does: `write(draft, text)`, `remove(draft)`."""
    import inproc

    from collins.service.core import ServiceCore
    from collins.store import SessionStore

    monkeypatch.setenv("COLLINS_WEB_DIR", str(tmp_path / "web"))
    core = ServiceCore(state=rig.state, state_dir=tmp_path / "pty")
    core.start_store(SessionStore(rig.state))
    client = inproc.LoopbackServer(core).connect(lambda *_a: None, lambda *_a: None)
    rig.core, rig.copies = core, core.draft_copies
    rig.restart()

    def put(draft_id, value):
        asked = {"t": "state.set", "key": "new_chat_drafts", "entry": draft_id, "value": value}
        return client.request(asked)

    def write(draft_id, text, **kw):
        return put(draft_id, {**rig.state.get_new_chat_draft(draft_id), "text": text, **kw})

    def whole(value):
        return client.request({"t": "state.set", "key": "new_chat_drafts", "value": value})

    rig.put, rig.write, rig.whole = put, write, whole
    rig.remove = lambda draft_id: put(draft_id, None)
    rig.told = lambda: [row["msgid"] for row in rig.state.get_notifications()]
    yield rig
    core.shutdown()


def others(rig, draft):
    return [record for draft_id, record in rig.drafts().items() if draft_id != draft]


def test_a_window_that_writes_over_a_phones_text(service):
    page = service.page()
    draft = page.save("the phone's").draft
    stored = service.drafts()[draft]
    service.state.new_chat_drafts[draft]["layout"] = {"mode": "right"}
    service.write(draft, "the window's", web=True)
    assert service.drafts()[draft]["text"] == "the window's" and "web" not in service.drafts()[draft]
    [kept] = others(service, draft)
    assert (kept["text"], kept["cwd"]) == ("the phone's", stored["cwd"])
    assert kept["created"] > stored["created"] and not {"layout", "web"} & set(kept)
    assert service.told() == [webdrafts.OVERWRITTEN_MSGID]
    # The page goes on in that copy, and there is no third draft.
    moved = page.save("the phone's, and more")
    assert moved.copied == "moved" and moved.draft != draft and moved.reply()["copied"] == "moved"
    assert service.texts() == ["the phone's, and more", "the window's"]
    assert service.drafts()[moved.draft]["web"] is True and moved.draft == page.draft


@pytest.mark.parametrize("text", ["the phone's", "the phone's, typed on"])
def test_a_window_that_loses_nothing(service, text):
    draft = service.page().save("the phone's").draft
    service.write(draft, text)
    assert service.texts() == [text] and service.told() == [] and "web" not in service.drafts()[draft]


def test_a_window_that_removes_a_phones_text(service):
    page = service.page()
    draft = page.save("the phone's").draft
    service.remove(draft)
    assert service.texts() == ["the phone's"] and draft not in service.drafts()
    assert service.told() == [webdrafts.REMOVED_MSGID]
    assert page.save("the phone's on").copied == "moved" and service.texts() == ["the phone's on"]


@pytest.mark.parametrize("key", [ALPHA, CHATS_GROUP])
@pytest.mark.parametrize("gone", [False, True])
def test_a_draft_that_only_reads_the_same_is_not_written_over(service, key, gone):
    page, twin = service.page(key=key), service.page(key=key)
    draft, other = page.save("hello").draft, twin.save("hello").draft
    service.put(draft, newchat.seen_draft(service.drafts()[draft]))  # shown, so it leaves no copy
    if gone:
        service.remove(draft)
    else:
        service.write(draft, "the window's")
    before = service.drafts()[other]
    saved = page.save("goodbye")
    assert saved.copied == ("gone" if gone else "changed") and saved.draft not in (draft, other)
    assert service.drafts()[other] == before and service.told() == []


@pytest.mark.parametrize("remove", [False, True])
def test_a_page_whose_copy_is_forgotten_or_changed_makes_another(service, remove):
    for restarted in (True, False):
        page = service.page()
        draft = page.save("the phone's").draft
        service.remove(draft) if remove else service.write(draft, "the window's")
        copy = service.copies[draft]
        service.restart() if restarted else service.write(copy, "changed in the window")
        kept = service.drafts()[copy]
        saved = page.save("the phone's, and more")
        assert saved.copied == ("gone" if remove else "changed") and saved.draft != copy
        assert service.drafts()[copy] == kept


def test_the_last_copy_of_a_draft_is_the_one_gone_on_in(service):
    """Copied, and the page has not heard; another page writes the draft, which
    is copied again. The first page's text is in the older copy: not its own."""
    page = service.page()
    draft = page.save("first").draft
    service.write(draft, "the window's")
    first = service.copies[draft]
    service.page(draft).save("second")
    service.write(draft, "the window's again")
    assert service.copies[draft] != first and list(service.copies) == [draft]
    assert page.save("first, and more").copied == "changed"
    assert service.texts() == ["first", "first, and more", "second", "the window's again"]


def test_a_copy_that_is_copied_itself(service):
    page = service.page()
    draft = page.save("one").draft
    service.remove(draft)
    copy = page.save("one two").draft
    assert copy == service.copies[draft]
    service.remove(copy)
    assert page.save("one two three").copied == "moved" and page.draft == service.copies[copy]
    assert service.texts() == ["one two three"]


def test_the_copies_remembered_are_bounded():
    copies = webdrafts.Copies()
    for n in range(webdrafts.COPIES_KEPT_MAX):
        copies.add(webdrafts.Kept(f"d{n}", f"c{n}", {}, ""))
    copies.add(webdrafts.Kept("d0", "again", {}, ""))
    copies.add(webdrafts.Kept("new", "c", {}, ""))
    assert len(copies) == webdrafts.COPIES_KEPT_MAX and copies["d0"] == "again" and "d1" not in copies


@pytest.mark.parametrize("remove", [False, True])
def test_a_chats_copy_shares_the_folder_and_is_gone_on_in(service, remove):
    page = service.page(key=CHATS_GROUP)
    draft = page.save("hello").draft
    cwd = service.drafts()[draft]["cwd"]
    service.remove(draft) if remove else service.write(draft, "the window's")
    assert os.listdir(chats.CHATS_DIR) == [os.path.basename(cwd)]
    saved = page.save("hello there")
    assert saved.copied == "moved" and saved.draft == service.copies[draft]
    assert service.drafts()[saved.draft]["cwd"] == cwd


def test_an_unmarked_record_is_the_windows_own(service):
    draft = service.window("draft-a", "typed in a window")
    service.write(draft, "other words")
    service.remove(draft)
    assert service.drafts() == {} and service.told() == []


def test_white_space_is_no_text(service):
    draft = service.window("draft-a", " \n", layout={"mode": "right"})
    service.state.new_chat_drafts[draft]["web"] = True
    service.write(draft, "x")
    assert service.texts() == ["x"] and service.told() == []


def test_the_mark_is_the_services_alone(service):
    record = newchat.draft_record(service.work, "claude", "x", None, None, 1.0)
    service.put("draft-a", {**record, "web": True})
    assert "web" not in service.drafts()["draft-a"]
    service.whole({"draft-a": {**record, "web": True}, "draft-b": {**record, "web": True}, "bad": record})
    assert sorted(service.drafts()) == ["draft-a", "draft-b"]
    assert not any("web" in kept for kept in service.drafts().values())


def test_all_the_drafts_written_at_once(service):
    over = service.page().save("written over").draft
    out = service.page().save("left out").draft
    on = service.page().save("typed").draft
    record = newchat.draft_record(service.work, "claude", "", None, None, 1.0)
    service.whole({over: {**record, "text": "no"}, on: {**record, "text": "typed on"}})
    assert out not in service.drafts()
    assert service.texts() == ["left out", "no", "typed on", "written over"]
    assert sorted(service.told()) == sorted([webdrafts.OVERWRITTEN_MSGID, webdrafts.REMOVED_MSGID])


def test_a_write_that_is_not_taken_keeps_nothing(service):
    from collins.api.protocol import RequestRefused

    draft = service.page().save("the phone's").draft
    for value in ("words", {"text": "no cwd"}, []):
        with pytest.raises(RequestRefused):
            service.put(draft, value)
    assert service.texts() == ["the phone's"] and service.told() == []


@pytest.mark.parametrize("broken", ["before_client_write", "notify"])
def test_nothing_here_fails_a_windows_write(service, monkeypatch, broken):
    draft = service.page().save("the phone's").draft
    if broken == "notify":
        monkeypatch.setattr(service.core, "_web_notify", lambda *_a: 1 / 0)
    else:
        monkeypatch.setattr(webdrafts, broken, lambda *_a: 1 / 0)
    service.write(draft, "the window's")
    assert service.drafts()[draft]["text"] == "the window's"
    assert len(service.drafts()) == (2 if broken == "notify" else 1)


def test_the_copy_and_the_write_are_one_save(service):
    draft = service.page().save("the phone's").draft
    saves, before = [], service.state.on_saved
    service.state.on_saved = lambda *args: (saves.append(service.texts()), before(*args))
    service.core._web_notify = lambda *_a: None
    service.write(draft, "the window's")
    assert saves == [["the phone's", "the window's"]]


def test_the_mark_is_the_services_when_the_look_fails_too(service, monkeypatch):
    monkeypatch.setattr(webdrafts, "before_client_write", lambda *_a: 1 / 0)
    record = newchat.draft_record(service.work, "claude", "x", None, None, 1.0)
    service.put("draft-a", {**record, "web": True})
    assert service.drafts() == {"draft-a": record}
    service.whole({"draft-b": {**record, "web": True}, "draft-c": "no record"})
    assert service.drafts() == {"draft-b": record}
    service.remove("draft-b")
    assert service.drafts() == {}


@pytest.mark.parametrize("remove", [False, True])
def test_the_mark_outlives_the_service(service, app_state, remove):
    draft = service.page().save("the phone's").draft
    record = app_state.AppState(migrate=True, device=False).get_new_chat_draft(draft)  # from disk
    assert record["web"] is True
    drafts = json.loads(json.dumps({draft: record}))
    written = None if remove else {**record, "text": "the window's"}
    _value, [(source, _id, kept, msgid)] = webdrafts.before_client_write(drafts, draft, written)
    assert (source, kept["text"]) == (draft, "the phone's")
    assert msgid == (webdrafts.REMOVED_MSGID if remove else webdrafts.OVERWRITTEN_MSGID)


def test_the_ordinary_road_makes_no_copy(service):
    """Written on the phone, shown in a window, changed there and sent; or
    thrown away from the sidebar, which quotes it."""
    draft = service.page().save("the phone's").draft
    service.put(draft, newchat.seen_draft(service.drafts()[draft]))
    assert "web" not in service.drafts()[draft]
    service.write(draft, "something else")
    service.remove(draft)
    other = service.page().save("another").draft
    service.put(other, newchat.seen_draft(service.drafts()[other]))
    service.remove(other)
    assert service.drafts() == {} and service.told() == []


def test_the_phone_saves_again_before_the_window_says_it_is_shown(service):
    page = service.page()
    draft = page.save("early").draft
    shown = newchat.seen_draft(service.drafts()[draft])
    page.save("late, and other words")
    service.put(draft, shown)
    assert service.texts() == ["early", "late, and other words"]
    assert service.told() == [webdrafts.OVERWRITTEN_MSGID]


def test_a_window_that_shows_the_draft_is_no_conflict_for_the_phone(service):
    page = service.page()
    draft = page.save("one").draft
    service.put(draft, {**newchat.seen_draft(service.drafts()[draft]), "layout": {"mode": "right"}})
    again = page.save("one two")
    assert (again.draft, again.copied) == (draft, "") and service.drafts()[draft]["web"] is True
    assert service.drafts()[draft]["layout"] == {"mode": "right"}


def test_a_save_reaches_every_window(service):
    """By the road of the window's own writes."""
    import inproc

    heard = []
    window = inproc.LoopbackServer(service.core).connect(lambda *_a: None, heard.append)
    window.request({"t": "subscribe"})
    heard.clear()
    draft = service.page().save("the phone's").draft
    texts = [e["value"]["text"] for e in heard if e.get("key") == "new_chat_drafts" and e["entry"] == draft]
    assert texts == ["the phone's"]
