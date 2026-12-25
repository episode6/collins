# New in the ghackett fork of agent-session-manager (GPL-3.0).

import hashlib

import pytest

from collins import newchat


def test_draft_ids_are_distinct_and_recognisable():
    a, b = newchat.new_draft_id(), newchat.new_draft_id()
    assert a != b
    assert newchat.is_draft_id(a) and newchat.is_draft_id(b)
    assert not newchat.is_draft_id("placeholder-3")
    assert not newchat.is_draft_id("4f3c1c2e-0000-4000-8000-000000000000")
    assert not newchat.is_draft_id(newchat.DRAFT_PREFIX)  # a bare prefix names nothing
    assert not newchat.is_draft_id(None)


def test_draft_worthy_needs_text_or_a_panel():
    assert not newchat.draft_worthy("", False)
    assert not newchat.draft_worthy("  \n\t", False)  # an emptied box
    assert newchat.draft_worthy("fix the tests", False)
    assert newchat.draft_worthy("", True)  # a shell open beside the screen


def test_draft_record_omits_untouched_slots():
    record = newchat.draft_record("/p", "claude", "hi", None, None, 12.5)
    assert record == {"cwd": "/p", "provider": "claude", "text": "hi", "created": 12.5}
    record = newchat.draft_record("/p", "claude", "", False, {"mode": "bottom"}, 1)
    assert record["worktree"] is False
    assert record["layout"] == {"mode": "bottom"}
    assert record["created"] == 1.0


def test_valid_draft_roundtrips_a_good_record():
    record = newchat.draft_record("/p", "claude", "hi", True, {"mode": "right"}, 3.0)
    assert newchat.valid_draft(record) == record
    record = newchat.draft_record("/p", "claude", "hi", None, None, 3.0, sandbox=True)
    assert record["sandbox"] is True
    assert newchat.valid_draft(record) == record


def test_draft_record_keeps_the_sandbox_box_only_when_touched():
    record = newchat.draft_record("/p", "claude", "hi", None, None, 1.0, sandbox=None)
    assert "sandbox" not in record
    record = newchat.draft_record("/p", "claude", "hi", None, None, 1.0, sandbox=False)
    assert record["sandbox"] is False
    assert newchat.valid_draft({"cwd": "/p", "sandbox": "yes"}) == {
        "cwd": "/p", "provider": "claude", "text": "", "created": 0.0,
    }


def test_effective_sandbox_follows_choice_then_default_never_without_a_box():
    assert newchat.effective_sandbox(None, True, True)
    assert not newchat.effective_sandbox(None, False, True)
    assert newchat.effective_sandbox(True, False, True)
    assert not newchat.effective_sandbox(False, True, True)
    assert not newchat.effective_sandbox(True, True, False)
    assert not newchat.effective_sandbox(None, True, False)


def test_valid_draft_drops_malformed_records():
    assert newchat.valid_draft(None) is None
    assert newchat.valid_draft("nope") is None
    assert newchat.valid_draft({}) is None  # no directory to open it in
    assert newchat.valid_draft({"cwd": ""}) is None
    assert newchat.valid_draft({"cwd": 3}) is None


def test_valid_draft_repairs_optional_slots():
    clean = newchat.valid_draft(
        {
            "cwd": "/p",
            "text": 7,  # not a string
            "provider": "",  # empty
            "worktree": "yes",  # not a bool
            "layout": [],  # not a dict
            "created": "then",  # not a number
        }
    )
    assert clean == {"cwd": "/p", "provider": "claude", "text": "", "created": 0.0}


def test_draft_label_is_the_first_line_with_words():
    assert newchat.draft_label("\n  \nFix   the\tbug\nmore", "Draft") == "Fix the bug"
    assert newchat.draft_label("", "Draft") == "Draft"
    assert newchat.draft_label("   \n\n", "Draft") == "Draft"


def test_draft_label_caps_a_long_line():
    label = newchat.draft_label("x" * 200, "Draft")
    assert len(label) == newchat._LABEL_CHARS
    assert label.endswith("…")
    exact = "y" * newchat._LABEL_CHARS
    assert newchat.draft_label(exact, "Draft") == exact


def test_effective_worktree_follows_choice_then_default_never_outside_git():
    assert newchat.effective_worktree(None, True, True)
    assert not newchat.effective_worktree(None, False, True)
    assert newchat.effective_worktree(True, False, True)
    assert not newchat.effective_worktree(False, True, True)
    assert not newchat.effective_worktree(True, True, False)


def test_a_send_before_the_checkout_answer_carries_the_hidden_boxes_wish():
    """Nit 3 of PR 614's Fable review: the box is hidden until the service
    says the directory is a checkout, and a hidden box read as unticked
    launched a default-on project without its worktree for a Send that
    beat the answer. The wish crosses instead; the window holds it to the
    answer (`TerminalTab.when_checkout_known`)."""
    assert newchat.worktree_wish(True, None)  # not answered yet: the wish
    assert not newchat.worktree_wish(False, None)
    assert newchat.worktree_wish(True, True)
    assert not newchat.worktree_wish(False, True)
    assert not newchat.worktree_wish(True, False)  # known: no checkout, no box


def test_a_sends_outcome_is_the_wish_and_the_answer_and_never_plain_on_no_answer():
    """The window's launch rule (`MainWindow._on_new_chat_send`). The
    verification of PR 614, S2: a wish the service could not answer used to
    launch plain, in the checkout the worktree was meant to protect."""
    assert newchat.send_outcome(True, True) == newchat.SEND_WORKTREE
    assert newchat.send_outcome(True, False) == newchat.SEND_PLAIN  # no checkout: the flag means nothing
    assert newchat.send_outcome(True, None) == newchat.SEND_REFUSED  # could not ask: no launch
    # no wish needs no answer, whatever it would have been
    for answer in (True, False, None):
        assert newchat.send_outcome(False, answer) == newchat.SEND_PLAIN
    # and a wish before the answer is still a wish at the outcome
    assert newchat.send_outcome(newchat.worktree_wish(True, None), True) == newchat.SEND_WORKTREE


def test_a_held_sends_answer_launches_only_while_the_hold_and_the_tab_stand():
    assert newchat.send_goes_on(True, True)
    assert not newchat.send_goes_on(False, True)  # called off: the page left the window
    assert not newchat.send_goes_on(True, False)  # the tab went
    assert not newchat.send_goes_on(False, False)


def test_a_drafts_worktree_choice_survives_the_wait_for_the_answer():
    assert newchat.worktree_draft_choice(True, True, None) is True
    assert newchat.worktree_draft_choice(False, True, None) is False
    assert newchat.worktree_draft_choice(True, False, None) is None  # the default, not a choice
    assert newchat.worktree_draft_choice(True, True, True) is True
    assert newchat.worktree_draft_choice(True, False, True) is None
    assert newchat.worktree_draft_choice(True, True, False) is None  # no box at all


def test_draft_record_keeps_a_model_pick_only():
    record = newchat.draft_record("/p", "claude", "hi", None, None, 1.0, model="")
    assert "model" not in record  # the default is re-read, not kept
    record = newchat.draft_record("/p", "claude", "hi", None, None, 1.0, model="claude-opus-5")
    assert record["model"] == "claude-opus-5"
    assert newchat.valid_draft(record) == record


def test_valid_draft_repairs_the_model_slot():
    assert "model" not in newchat.valid_draft({"cwd": "/p", "model": 3})
    assert "model" not in newchat.valid_draft({"cwd": "/p", "model": "  "})
    assert newchat.valid_draft({"cwd": "/p", "model": " sonnet "})["model"] == "sonnet"


def test_draft_record_keeps_an_effort_pick_only():
    record = newchat.draft_record("/p", "claude", "hi", None, None, 1.0, effort="")
    assert "effort" not in record  # the default is re-read, not kept
    record = newchat.draft_record("/p", "claude", "hi", None, None, 1.0, effort="xhigh")
    assert record["effort"] == "xhigh"
    assert newchat.valid_draft(record)["effort"] == "xhigh"


def test_valid_draft_repairs_the_effort_slot():
    assert "effort" not in newchat.valid_draft({"cwd": "/p", "effort": 3})
    assert "effort" not in newchat.valid_draft({"cwd": "/p", "effort": "  "})
    assert newchat.valid_draft({"cwd": "/p", "effort": " low "})["effort"] == "low"


# -- a draft that is written from two sides (the web's, and a window's) ----------------------------


@pytest.mark.parametrize("mark, kept", [(True, True), (False, False), (1, False), ("yes", False)])
def test_the_webs_mark_is_true_or_nothing(mark, kept):
    record = newchat.draft_record("/p", "claude", "hi", None, None, 1.0)
    assert "web" not in record
    clean = newchat.valid_draft({**record, "web": mark})
    assert clean == ({**record, "web": True} if kept else record)
    assert newchat.seen_draft(clean) == record


def test_what_a_person_edits_of_a_draft():
    bare = {"cwd": "/p"}
    assert newchat.draft_content(bare) == ["", "", "", None, None]
    record = newchat.draft_record("/p", "claude", "é", True, None, 1.0, "m", "high", sandbox=False)
    assert newchat.draft_content(record) == ["é", "m", "high", True, False]
    base = newchat.draft_fingerprint(record)
    assert base == hashlib.sha256(b'["\\u00e9","m","high",true,false]').hexdigest()
    beside = {"created": 9.0, "cwd": "/q", "provider": "other", "layout": {"mode": "right"}, "web": True}
    assert newchat.draft_fingerprint({**record, **beside}) == base
    others = {"text": "e", "model": "", "effort": "low", "worktree": None, "sandbox": True}
    for slot, value in others.items():
        assert newchat.draft_fingerprint({**record, slot: value}) != base, slot


def test_a_screen_with_nothing_new_is_stale_when_the_draft_moved():
    def of(text):
        return newchat.draft_record("/p", "claude", text, None, None, 1.0)

    shown, typed = newchat.draft_content(of("shown")), newchat.draft_content(of("typed"))
    for now, stated, existing, stale in (
        (shown, shown, of("shown"), False),  # nobody else wrote
        (shown, shown, of("theirs"), True),
        (shown, shown, None, True),  # started, or deleted, elsewhere
        (typed, shown, of("theirs"), False),  # the person typed since
        (typed, shown, None, False),
        (shown, None, of("theirs"), False),  # it never said what it shows
        (shown, None, None, False),
    ):
        assert newchat.screen_is_stale(now, stated, existing) is stale, (now, stated, existing)
