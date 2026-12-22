# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-04. Full change history: git log for this file.

import json

import pytest

from collins.transcript import TranscriptModel


def _write(path, lines):
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")


def test_no_change_when_nothing_new(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_touch_line("Write", "file_path", "/proj/a.py")])
    m = TranscriptModel(p)
    assert m.update() is True
    assert m.update() is False  # no new bytes


def test_missing_file(tmp_path):
    m = TranscriptModel(tmp_path / "nope.jsonl")
    assert m.update() is False
    assert m.touched_files() == []
    assert m.pull_requests() == []


# -- pr-link records --------------------------------------------------------


def _pr_line(number, repo="episode6/collins"):
    return {
        "type": "pr-link",
        "sessionId": "s1",
        "prNumber": number,
        "prUrl": f"https://github.com/{repo}/pull/{number}",
        "prRepository": repo,
        "timestamp": "2026-07-27T00:43:57.325Z",
    }


def test_no_pr_link_means_no_prs(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_touch_line("Write", "file_path", "/proj/a.py")])
    m = TranscriptModel(p)
    m.update()
    assert m.pull_requests() == []


def test_every_linked_pr_is_kept_oldest_first(tmp_path):
    """A session opens PRs one after another; the footer shows all of them, in
    the order they were opened."""
    p = tmp_path / "s.jsonl"
    _write(p, [_pr_line(40), _touch_line("Write", "file_path", "/p/a.py"),
               _pr_line(55), _pr_line(61)])
    m = TranscriptModel(p)
    m.update()
    prs = m.pull_requests()
    assert [pr.number for pr in prs] == [40, 55, 61]
    assert prs[0].repository == "episode6/collins"
    assert prs[2].url.endswith("/pull/61")


def test_pr_link_is_picked_up_incrementally(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_touch_line("Write", "file_path", "/proj/a.py")])
    m = TranscriptModel(p)
    m.update()
    assert m.pull_requests() == []
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_pr_line(55)) + "\n")
    assert m.update() is True
    assert [pr.number for pr in m.pull_requests()] == [55]


def test_repeated_pr_link_is_not_a_change(tmp_path):
    """The same link re-emitted must not report a change — it would retrigger
    footer work on every poll for the rest of the session."""
    p = tmp_path / "s.jsonl"
    _write(p, [_pr_line(55)])
    m = TranscriptModel(p)
    assert m.update() is True
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_pr_line(55)) + "\n")
    assert m.update() is False
    assert [pr.number for pr in m.pull_requests()] == [55]


def test_a_re_emitted_link_does_not_reorder_the_list(tmp_path):
    """Claude re-emits earlier links on resume/compact: the oldest PR must keep
    its place at the head of the row rather than jumping to the end."""
    p = tmp_path / "s.jsonl"
    _write(p, [_pr_line(40), _pr_line(55), _pr_line(40)])
    m = TranscriptModel(p)
    m.update()
    assert [pr.number for pr in m.pull_requests()] == [40, 55]


def test_set_path_clears_the_prs(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_pr_line(55)])
    m = TranscriptModel(p)
    m.update()
    m.set_path(tmp_path / "other.jsonl")
    assert m.pull_requests() == []


def test_truncated_transcript_clears_the_prs(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_pr_line(55)])
    m = TranscriptModel(p)
    m.update()
    _write(p, [{"type": "mode"}])  # rewritten shorter, no pr-link
    m.update()
    assert m.pull_requests() == []


# -- relocation (the CLI re-homes a transcript when the session changes dir) --


def _move(src, dst_dir, name):
    """What the CLI does on entering a worktree: same file, new project dir."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / name
    src.rename(dst)
    return dst


def test_relocate_keeps_what_was_already_parsed(tmp_path):
    old = tmp_path / "proj-repo" / "s.jsonl"
    old.parent.mkdir()
    _write(old, [_pr_line(40), _touch_line("Write", "file_path", "/proj/a.py")])
    m = TranscriptModel(old)
    m.update()
    assert [pr.number for pr in m.pull_requests()] == [40]
    assert m.touched_files() == ["/proj/a.py"]

    new = _move(old, tmp_path / "proj-repo-worktree", "s.jsonl")
    m.relocate(new)

    assert m.path == new
    # Nothing re-read yet, and nothing lost.
    assert [pr.number for pr in m.pull_requests()] == [40]
    assert m.touched_files() == ["/proj/a.py"]


def test_relocate_reads_only_what_was_appended_after_the_move(tmp_path):
    old = tmp_path / "proj-repo" / "s.jsonl"
    old.parent.mkdir()
    _write(old, [_pr_line(40)])
    m = TranscriptModel(old)
    m.update()

    new = _move(old, tmp_path / "proj-repo-worktree", "s.jsonl")
    m.relocate(new)
    assert m.update() is False  # same bytes, nothing new to ingest

    _write(new, [_pr_line(40), _pr_line(55)])
    assert m.update() is True
    assert [pr.number for pr in m.pull_requests()] == [40, 55]


def test_relocate_keeps_tailing_across_the_move(tmp_path):
    """The regression: a session that moves keeps reporting new PRs."""
    old = tmp_path / "proj-repo" / "s.jsonl"
    old.parent.mkdir()
    _write(old, [_pr_line(40)])
    m = TranscriptModel(old)
    m.update()

    new = _move(old, tmp_path / "proj-repo-worktree", "s.jsonl")
    # Without relocate the model tails a path that no longer exists.
    assert m.update() is False
    assert m.path.exists() is False

    m.relocate(new)
    _write(new, [_pr_line(40), _pr_line(55)])
    assert m.update() is True
    assert [pr.number for pr in m.pull_requests()] == [40, 55]


def test_set_path_resets_where_relocate_does_not(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_pr_line(40)])
    m = TranscriptModel(p)
    m.update()
    assert [pr.number for pr in m.pull_requests()] == [40]

    m.set_path(p)  # a different session's file: start clean
    assert m.pull_requests() == []


def test_relocate_onto_a_shorter_file_starts_over(tmp_path):
    old = tmp_path / "proj-repo" / "s.jsonl"
    old.parent.mkdir()
    _write(old, [_pr_line(40), _pr_line(55), _pr_line(60)])
    m = TranscriptModel(old)
    m.update()
    assert [pr.number for pr in m.pull_requests()] == [40, 55, 60]

    new = tmp_path / "proj-repo-worktree" / "s.jsonl"
    new.parent.mkdir()
    _write(new, [_pr_line(77)])  # shorter than the read offset
    old.unlink()
    m.relocate(new)
    assert m.update() is True
    assert [pr.number for pr in m.pull_requests()] == [77]


def test_relocate_accepts_a_string_path(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_pr_line(40)])
    m = TranscriptModel(p)
    m.update()
    m.relocate(str(p))
    assert m.path == p


# -- agent-touched files -------------------------------------------------------


def _touch_line(tool, key, path):
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t1", "name": tool,
                         "input": {key: path}}],
        },
    }


def test_touched_files_records_write_tools_newest_first(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [
        _touch_line("Write", "file_path", "/proj/a.py"),
        _touch_line("Edit", "file_path", "/proj/b.py"),
        _touch_line("NotebookEdit", "notebook_path", "/proj/c.ipynb"),
    ])
    m = TranscriptModel(p)
    assert m.update() is True
    assert m.touched_files() == ["/proj/c.ipynb", "/proj/b.py", "/proj/a.py"]


def test_touched_files_ignores_reads_and_other_tools(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [
        _touch_line("Read", "file_path", "/proj/read.py"),
        _touch_line("Glob", "path", "/proj"),
        _touch_line("Bash", "command", "ls"),
    ])
    m = TranscriptModel(p)
    m.update()
    assert m.touched_files() == []


def test_retouching_a_file_moves_it_to_the_front(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [
        _touch_line("Write", "file_path", "/proj/a.py"),
        _touch_line("Write", "file_path", "/proj/b.py"),
        _touch_line("Edit", "file_path", "/proj/a.py"),
    ])
    m = TranscriptModel(p)
    m.update()
    assert m.touched_files() == ["/proj/a.py", "/proj/b.py"]


def test_retouching_the_most_recent_file_is_not_a_change(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_touch_line("Edit", "file_path", "/proj/a.py")])
    m = TranscriptModel(p)
    m.update()
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_touch_line("Edit", "file_path", "/proj/a.py")) + "\n")
    assert m.update() is False
    assert m.touched_files() == ["/proj/a.py"]


def test_touched_files_capped_at_30(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_touch_line("Write", "file_path", f"/proj/f{i}.py") for i in range(40)])
    m = TranscriptModel(p)
    m.update()
    touched = m.touched_files()
    assert len(touched) == 30
    assert touched[0] == "/proj/f39.py"


def test_set_path_clears_touched_files(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_touch_line("Write", "file_path", "/proj/a.py")])
    m = TranscriptModel(p)
    m.update()
    m.set_path(None)
    assert m.touched_files() == []


# -- which model is answering --------------------------------------------------


def _reply_line(model, text="ok", sidechain=False):
    line = {
        "type": "assistant",
        "message": {"role": "assistant", "model": model,
                    "content": [{"type": "text", "text": text}]},
    }
    if sidechain:
        line["isSidechain"] = True
    return line


def test_no_reply_means_no_model(tmp_path):
    """A session that hasn't answered yet names no model — the footer has
    nothing to show until it does."""
    p = tmp_path / "s.jsonl"
    _write(p, [{"type": "user", "message": {"role": "user", "content": "hi"}}])
    m = TranscriptModel(p)
    m.update()
    assert m.model() is None


def test_model_comes_from_the_latest_reply(tmp_path):
    """A session can switch models mid-run; what it is answering with now is
    what the footer says."""
    p = tmp_path / "s.jsonl"
    _write(p, [_reply_line("claude-opus-5"), _reply_line("claude-sonnet-5")])
    m = TranscriptModel(p)
    m.update()
    assert m.model() == "claude-sonnet-5"


def _effort_line(effort, model="claude-opus-5", sidechain=False):
    # The CLI stamps the level on the line itself, beside the message.
    line = _reply_line(model, sidechain=sidechain)
    line["effort"] = effort
    return line


def test_no_reply_means_no_effort(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [{"type": "user", "message": {"role": "user", "content": "hi"}}])
    m = TranscriptModel(p)
    m.update()
    assert m.effort() is None
    # A reply from a CLI old enough not to stamp it names none either.
    _write(p, [_reply_line("claude-opus-5")])
    m.update()
    assert m.effort() is None


def test_effort_comes_from_the_latest_reply(tmp_path):
    """/effort moves it mid-run; the level the session answers at now is
    what the footer chip says."""
    p = tmp_path / "s.jsonl"
    _write(p, [_effort_line("high"), _effort_line("low")])
    m = TranscriptModel(p)
    m.update()
    assert m.effort() == "low"


def test_an_effort_switch_is_a_change_but_the_same_level_is_not(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_effort_line("high")])
    m = TranscriptModel(p)
    assert m.update() is True
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_effort_line("high")) + "\n")
    assert m.update() is False  # every turn repeats it; that is not news
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_effort_line("xhigh")) + "\n")
    assert m.update() is True
    assert m.effort() == "xhigh"


def test_a_subagents_effort_is_not_the_sessions(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_effort_line("high"), _effort_line("low", sidechain=True)])
    m = TranscriptModel(p)
    m.update()
    assert m.effort() == "high"


def test_set_path_clears_the_effort(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_effort_line("high")])
    m = TranscriptModel(p)
    m.update()
    assert m.effort() == "high"
    m.set_path(None)
    assert m.effort() is None


def test_a_switch_is_a_change_but_the_same_model_is_not(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_reply_line("claude-opus-5")])
    m = TranscriptModel(p)
    assert m.update() is True
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_reply_line("claude-opus-5")) + "\n")
    assert m.update() is False  # every turn repeats it; that is not news
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_reply_line("claude-sonnet-5")) + "\n")
    assert m.update() is True
    assert m.model() == "claude-sonnet-5"


def test_synthetic_replies_do_not_count(tmp_path):
    """The CLI's own interjections (API errors, interrupts) are stamped
    <synthetic>: no model answered them, so the real one stands."""
    p = tmp_path / "s.jsonl"
    _write(p, [_reply_line("claude-opus-5"), _reply_line("<synthetic>", "API Error")])
    m = TranscriptModel(p)
    m.update()
    assert m.model() == "claude-opus-5"


def test_subagent_replies_do_not_count(tmp_path):
    """A Haiku search agent runs inside an Opus session; the session is still
    on Opus."""
    p = tmp_path / "s.jsonl"
    _write(p, [_reply_line("claude-opus-5"),
               _reply_line("claude-haiku-4-5-20251001", sidechain=True)])
    m = TranscriptModel(p)
    m.update()
    assert m.model() == "claude-opus-5"


def test_one_line_can_carry_both_a_model_and_a_touch(tmp_path):
    """Tool-use turns are stamped with a model like any other reply; the same
    pass reads both out of them."""
    p = tmp_path / "s.jsonl"
    line = _touch_line("Write", "file_path", "/proj/a.py")
    line["message"]["model"] = "claude-opus-5"
    _write(p, [line])
    m = TranscriptModel(p)
    m.update()
    assert m.model() == "claude-opus-5"
    assert m.touched_files() == ["/proj/a.py"]


def test_set_path_clears_the_model(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_reply_line("claude-opus-5")])
    m = TranscriptModel(p)
    m.update()
    m.set_path(tmp_path / "other.jsonl")
    assert m.model() is None


def test_relocate_keeps_the_model(tmp_path):
    """Entering a worktree moves the file, not the session."""
    old = tmp_path / "proj-repo" / "s.jsonl"
    old.parent.mkdir()
    _write(old, [_reply_line("claude-opus-5")])
    m = TranscriptModel(old)
    m.update()
    m.relocate(_move(old, tmp_path / "proj-repo-worktree", "s.jsonl"))
    assert m.model() == "claude-opus-5"


# -- the session's permission mode -------------------------------------------


def _mode_line(mode):
    """The bare record the CLI writes each time the mode changes (shift+tab)."""
    return {"type": "permission-mode", "permissionMode": mode, "sessionId": "s1"}


def _prompt_line(text="hi", mode=None):
    """A user turn; the CLI stamps each one with the session's current mode."""
    line = {"type": "user", "message": {"role": "user", "content": text}}
    if mode is not None:
        line["permissionMode"] = mode
    return line


def test_no_mode_recorded_means_none(tmp_path):
    """Old CLIs never stamp a mode; the model says so rather than guessing."""
    p = tmp_path / "s.jsonl"
    _write(p, [_prompt_line(), _reply_line("claude-opus-5")])
    m = TranscriptModel(p)
    m.update()
    assert m.permission_mode() is None


def test_mode_comes_from_the_latest_line(tmp_path):
    """The user cycles modes mid-session; the last one recorded is the mode
    the session is in now."""
    p = tmp_path / "s.jsonl"
    _write(p, [_mode_line("default"), _prompt_line(mode="default"),
               _mode_line("acceptEdits"), _mode_line("plan")])
    m = TranscriptModel(p)
    m.update()
    assert m.permission_mode() == "plan"


def test_user_turns_carry_the_mode_too(tmp_path):
    """Every user line is stamped, so a session with no explicit mode-change
    record still reports the mode it runs in."""
    p = tmp_path / "s.jsonl"
    _write(p, [_prompt_line(mode="auto")])
    m = TranscriptModel(p)
    m.update()
    assert m.permission_mode() == "auto"


def test_a_junk_mode_is_ignored(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_mode_line("acceptEdits"), _mode_line(""), _mode_line(7)])
    m = TranscriptModel(p)
    m.update()
    assert m.permission_mode() == "acceptEdits"


def test_set_path_clears_the_mode(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_mode_line("plan")])
    m = TranscriptModel(p)
    m.update()
    m.set_path(tmp_path / "other.jsonl")
    assert m.permission_mode() is None


def test_relocate_keeps_the_mode(tmp_path):
    """Entering a worktree moves the file, not the session."""
    old = tmp_path / "proj-repo" / "s.jsonl"
    old.parent.mkdir()
    _write(old, [_mode_line("acceptEdits")])
    m = TranscriptModel(old)
    m.update()
    m.relocate(_move(old, tmp_path / "proj-repo-worktree", "s.jsonl"))
    assert m.permission_mode() == "acceptEdits"


# -- images the conversation named ------------------------------------------


def _said(text, *, role="assistant", cwd=None, at=None, sidechain=False, meta=False):
    line = {
        "type": role,
        "message": {"role": role, "content": [{"type": "text", "text": text}]},
    }
    if cwd:
        line["cwd"] = cwd
    if at:
        line["timestamp"] = at
    if sidechain:
        line["isSidechain"] = True
    if meta:
        line["isMeta"] = True
    return line


def _png(tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG")
    return path


def test_images_named_in_either_side_of_the_conversation_are_listed(tmp_path):
    mine = _png(tmp_path, "mine.png")
    theirs = _png(tmp_path, "theirs.png")
    p = tmp_path / "s.jsonl"
    _write(p, [
        _said(f"look at {mine}", role="user"),
        _said(f"and here's {theirs}"),
    ])
    m = TranscriptModel(p)
    assert m.update() is True
    assert {one.key for one in m.attachments()} == {str(mine), str(theirs)}


def test_a_mentioned_image_carries_its_line_as_context(tmp_path):
    shot = _png(tmp_path, "shot.png")
    p = tmp_path / "s.jsonl"
    _write(p, [_said(f"the toolbar is off by a pixel: {shot}")])
    m = TranscriptModel(p)
    m.update()
    (one,) = m.attachments()
    assert one.context == "the toolbar is off by a pixel:"
    assert one.caption is None


def test_a_relative_mention_resolves_against_the_message_cwd(tmp_path):
    shot = _png(tmp_path, "docs/shot.png")
    p = tmp_path / "s.jsonl"
    _write(p, [_said("see docs/shot.png", cwd=str(tmp_path))])
    m = TranscriptModel(p)
    m.update()
    assert [one.key for one in m.attachments()] == [str(shot)]


def test_a_mention_is_dated_by_the_message_that_made_it(tmp_path):
    """A transcript is read from byte 0, so a morning's worth of messages
    lands in one poll: stamping them `now` would file them all together."""
    from datetime import datetime

    shot = _png(tmp_path, "shot.png")
    p = tmp_path / "s.jsonl"
    _write(p, [_said(f"{shot} here", at="2026-06-01T10:00:00.000Z")])
    m = TranscriptModel(p)
    m.update()
    (one,) = m.attachments()
    assert one.at == one.last == datetime.fromisoformat("2026-06-01T10:00:00+00:00").timestamp()


def test_tool_input_and_output_are_not_scanned(tmp_path):
    """The bulk of a transcript is listings and diffs; a gallery of the
    images a conversation was about can't be drawn from those."""
    _png(tmp_path, "a.png")
    p = tmp_path / "s.jsonl"
    _write(p, [
        _touch_line("Write", "file_path", str(tmp_path / "a.png")),
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": f"{tmp_path}/a.png"},
        ]}},
    ])
    m = TranscriptModel(p)
    m.update()
    assert m.attachments() == []


def test_a_subagents_images_are_its_own(tmp_path):
    shot = _png(tmp_path, "shot.png")
    p = tmp_path / "s.jsonl"
    _write(p, [_said(f"found {shot}", sidechain=True)])
    m = TranscriptModel(p)
    m.update()
    assert m.attachments() == []


def test_injected_instruction_text_is_not_scanned(tmp_path):
    """A loaded skill (or slash-command expansion) lands in the transcript as
    a user entry flagged ``isMeta``: it is the harness speaking, not the
    conversation, and an example image a skill happens to name — one shipped
    in the repo, say — was never shown to anyone in this session."""
    _png(tmp_path, "data/screenshot.png")
    p = tmp_path / "s.jsonl"
    _write(p, [
        _said("the hero scene renders data/screenshot.png", role="user",
              cwd=str(tmp_path), meta=True),
    ])
    m = TranscriptModel(p)
    m.update()
    assert m.attachments() == []


def test_a_re_mentioned_image_is_not_a_change(tmp_path):
    """Repeating a path must not report a change on every poll — it would
    have the tab rewriting state.json for the rest of the session."""
    shot = _png(tmp_path, "shot.png")
    p = tmp_path / "s.jsonl"
    _write(p, [_said(f"{shot} again", at="2026-06-01T10:00:00.000Z")])
    m = TranscriptModel(p)
    assert m.update() is True
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_said(f"{shot} again", at="2026-06-01T10:00:00.000Z")) + "\n")
    assert m.update() is False


def test_a_later_mention_moves_an_image_up_the_list(tmp_path):
    a, b = _png(tmp_path, "a.png"), _png(tmp_path, "b.png")
    p = tmp_path / "s.jsonl"
    _write(p, [
        _said(f"{a}", at="2026-06-01T10:00:00.000Z"),
        _said(f"{b}", at="2026-06-01T10:05:00.000Z"),
        _said(f"{a} once more", at="2026-06-01T10:09:00.000Z"),
    ])
    m = TranscriptModel(p)
    m.update()
    assert [one.key for one in m.attachments()] == [str(a), str(b)]


def _sent_line(files, caption=None, *, cwd=None, sidechain=False):
    inp = {"files": files, "status": "normal"}
    if caption is not None:
        inp["caption"] = caption
    line = {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t1", "name": "SendUserFile",
                         "input": inp}],
        },
    }
    if cwd:
        line["cwd"] = cwd
    if sidechain:
        line["isSidechain"] = True
    return line


def test_images_sent_with_senduserfile_are_listed_with_their_caption(tmp_path):
    """An agent that hands the user pictures without naming them in prose
    still fills the panel: the tool call is the only place the paths and
    the caption ever appear."""
    dark = _png(tmp_path, "sheet-dark.png")
    light = _png(tmp_path, "sheet-light.png")
    p = tmp_path / "s.jsonl"
    _write(p, [_sent_line([str(dark), str(light)], "icon candidates")])
    m = TranscriptModel(p)
    assert m.update() is True
    by_key = {one.key: one for one in m.attachments()}
    assert set(by_key) == {str(dark), str(light)}
    assert all(one.caption == "icon candidates" for one in by_key.values())
    assert all(one.source == "lightbox" for one in by_key.values())


def test_a_sent_non_image_is_listed_as_a_file(tmp_path):
    """The delivery tool is the one feed that records more than pictures:
    a report handed straight to the user lands as a `file` row, with the
    call's caption — where the same path merely mentioned in prose (the
    scan) stays out of the panel."""
    report = tmp_path / "report.txt"
    report.write_text("words")
    p = tmp_path / "s.jsonl"
    _write(p, [_sent_line([str(report)], "the summary")])
    m = TranscriptModel(p)
    assert m.update() is True
    (one,) = m.attachments()
    assert one.key == str(report)
    assert one.kind == "file"
    assert one.caption == "the summary"


def test_a_non_image_mentioned_in_prose_is_still_not_listed(tmp_path):
    report = tmp_path / "report.txt"
    report.write_text("words")
    p = tmp_path / "s.jsonl"
    _write(p, [_said(f"wrote it all up in {report}")])
    m = TranscriptModel(p)
    m.update()
    assert m.attachments() == []


def test_a_sent_relative_path_resolves_against_the_message_cwd(tmp_path):
    shot = _png(tmp_path, "out/shot.png")
    p = tmp_path / "s.jsonl"
    _write(p, [_sent_line(["out/shot.png"], cwd=str(tmp_path))])
    m = TranscriptModel(p)
    m.update()
    assert [one.key for one in m.attachments()] == [str(shot)]


def test_a_sent_file_that_is_gone_is_not_listed(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_sent_line([str(tmp_path / "never-was.png")])])
    m = TranscriptModel(p)
    m.update()
    assert m.attachments() == []


def test_a_subagents_sent_images_are_its_own(tmp_path):
    shot = _png(tmp_path, "shot.png")
    p = tmp_path / "s.jsonl"
    _write(p, [_sent_line([str(shot)], sidechain=True)])
    m = TranscriptModel(p)
    m.update()
    assert m.attachments() == []


def test_a_sent_list_is_cut_to_the_stat_budget(tmp_path):
    """A real call sends a handful of files; a doctored transcript could
    send thousands, each costing a disk check on the update thread."""
    from collins import attachrecords

    first = _png(tmp_path, "first.png")
    last = _png(tmp_path, "last.png")
    padding = [str(tmp_path / f"gone-{i}.png") for i in range(attachrecords.MAX_SCAN_CANDIDATES)]
    p = tmp_path / "s.jsonl"
    _write(p, [_sent_line([str(first), *padding, str(last)])])
    m = TranscriptModel(p)
    m.update()
    assert [one.key for one in m.attachments()] == [str(first)]


def test_a_garbled_senduserfile_call_is_ignored(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [
        _sent_line("not-a-list"),
        _sent_line([None, 7, {}]),
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "t1", "name": "SendUserFile", "input": None},
        ]}},
    ])
    m = TranscriptModel(p)
    m.update()
    assert m.attachments() == []


def test_set_path_clears_the_images(tmp_path):
    shot = _png(tmp_path, "shot.png")
    p = tmp_path / "s.jsonl"
    _write(p, [_said(f"{shot}")])
    m = TranscriptModel(p)
    m.update()
    m.set_path(tmp_path / "other.jsonl")
    assert m.attachments() == []


# -- a switch the CLI has confirmed --------------------------------------------


def _command_line(command, args=""):
    # The CLI's echo of a slash command it ran locally.
    content = (
        f"<command-name>{command}</command-name>\n"
        f"            <command-message>{command[1:]}</command-message>\n"
        f"            <command-args>{args}</command-args>"
    )
    return {"type": "user", "message": {"role": "user", "content": content}}


def _stdout_line(text):
    return {
        "type": "user",
        "message": {"role": "user", "content": f"<local-command-stdout>{text}"},
    }


_MODEL_SET = "Set model to `Sonnet 5` and saved as your default for new sessions"
_EFFORT_SET = "Set effort level to low (saved as your default for new sessions): Quick"


def test_a_confirmed_model_switch_counts_before_the_next_reply(tmp_path):
    """/model posted from a picker moves the footer and the composer's
    button as soon as the CLI says it took, not when the next reply
    happens to stamp the new model."""
    p = tmp_path / "s.jsonl"
    _write(p, [_reply_line("claude-opus-5")])
    m = TranscriptModel(p)
    m.update()
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_command_line("/model", "claude-sonnet-5")) + "\n")
    assert m.update() is False  # armed, not yet confirmed
    assert m.model() == "claude-opus-5"
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_stdout_line(_MODEL_SET)) + "\n")
    assert m.update() is True
    assert m.model() == "claude-sonnet-5"


def test_a_confirmed_effort_switch_counts_before_the_next_reply(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(
        p, [_effort_line("high"), _command_line("/effort", "low"), _stdout_line(_EFFORT_SET)]
    )
    m = TranscriptModel(p)
    m.update()
    assert m.effort() == "low"


def test_the_effort_level_is_read_off_the_confirmation(tmp_path):
    """A bare /effort opens the CLI's own picker; the level it chose is
    only in what the CLI printed."""
    p = tmp_path / "s.jsonl"
    _write(
        p, [_command_line("/effort"), _stdout_line("Set effort level to xhigh (saved): Deeper")]
    )
    m = TranscriptModel(p)
    assert m.update() is True
    assert m.effort() == "xhigh"


def test_a_bare_model_command_waits_for_the_reply(tmp_path):
    """The CLI's picker names the model the way a person says it, which is
    no id — so nothing moves until the next reply spells one."""
    p = tmp_path / "s.jsonl"
    _write(p, [_reply_line("claude-opus-5"), _command_line("/model"), _stdout_line(_MODEL_SET)])
    m = TranscriptModel(p)
    m.update()
    assert m.model() == "claude-opus-5"


def test_a_refused_switch_moves_nothing(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(
        p,
        [
            _reply_line("claude-opus-5"),
            _command_line("/model", "bogus"),
            _stdout_line("Invalid model: bogus"),
            _effort_line("high"),
            _command_line("/effort", "silly"),
            _stdout_line("Invalid effort level: silly"),
        ],
    )
    m = TranscriptModel(p)
    m.update()
    assert m.model() == "claude-opus-5"
    assert m.effort() == "high"


def test_a_switch_output_needs_its_command(tmp_path):
    """Any other command's output, or one arriving with nothing armed, is
    not a switch — /model's confirmation text alone doesn't count."""
    p = tmp_path / "s.jsonl"
    _write(p, [_command_line("/help"), _stdout_line(_MODEL_SET), _stdout_line(_EFFORT_SET)])
    m = TranscriptModel(p)
    assert m.update() is False
    assert m.model() is None
    assert m.effort() is None


def test_the_same_switch_again_is_not_news(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_command_line("/effort", "low"), _stdout_line(_EFFORT_SET)])
    m = TranscriptModel(p)
    assert m.update() is True
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_command_line("/effort", "low")) + "\n")
        fh.write(json.dumps(_stdout_line(_EFFORT_SET)) + "\n")
    assert m.update() is False


def test_a_reply_after_a_switch_spells_the_id(tmp_path):
    """/model sonnet takes at once under the alias; the next reply names
    the model the alias resolved to, and that replaces it."""
    p = tmp_path / "s.jsonl"
    _write(p, [_command_line("/model", "sonnet"), _stdout_line(_MODEL_SET)])
    m = TranscriptModel(p)
    m.update()
    assert m.model() == "sonnet"
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_reply_line("claude-sonnet-5")) + "\n")
    assert m.update() is True
    assert m.model() == "claude-sonnet-5"


# -- the finish witnesses: turn ends and replies -----------------------------


def _turn_end_line(**extra):
    """The bare record the CLI appends at the end of every completed turn
    (measured 2026-09-07 on CLI 2.1.263, present since 2.1.226)."""
    line = {
        "type": "system",
        "subtype": "turn_duration",
        "durationMs": 1318,
        "messageCount": 2,
        "timestamp": "2026-09-08T01:03:36.801Z",
        "isSidechain": False,
        "isMeta": False,
        "version": "2.1.263",
    }
    line.update(extra)
    return line


def _plain_reply(**extra):
    line = {
        "type": "assistant",
        "message": {"role": "assistant", "model": "claude-sonnet-5",
                    "content": [{"type": "text", "text": "ok"}]},
    }
    line.update(extra)
    return line


def test_stamp_starts_at_zero_and_unloaded(tmp_path):
    m = TranscriptModel(tmp_path / "nope.jsonl")
    assert m.stamp == (0, 0)
    assert m.loaded is False
    m.update()
    assert m.loaded is False  # no file to read yet


def test_a_turn_end_and_a_reply_advance_the_stamp(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    assert m.loaded is True
    assert m.stamp == (1, 1)


def test_the_stamp_advances_incrementally(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_plain_reply()])
    m = TranscriptModel(p)
    m.update()
    assert m.stamp == (0, 1)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_turn_end_line()) + "\n")
    m.update()
    assert m.stamp == (1, 1)


def test_an_interrupted_turn_still_moves_the_stamp(tmp_path):
    # Escape writes no turn_duration; the partial reply is the witness.
    p = tmp_path / "s.jsonl"
    _write(p, [_plain_reply(), {"type": "user", "message": {"role": "user",
               "content": "[Request interrupted by user]"}}])
    m = TranscriptModel(p)
    m.update()
    assert m.stamp == (0, 1)


def test_sidechain_and_meta_lines_do_not_count(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [
        _plain_reply(isSidechain=True),
        _turn_end_line(isSidechain=True),
        _plain_reply(isMeta=True),
        _turn_end_line(isMeta=True),
    ])
    m = TranscriptModel(p)
    m.update()
    assert m.stamp == (0, 0)


def test_other_system_records_are_not_turn_ends(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_turn_end_line(subtype="stop_hook_summary"),
               {"type": "system", "subtype": "away_summary"}])
    m = TranscriptModel(p)
    m.update()
    assert m.stamp == (0, 0)


def test_set_path_zeroes_the_stamp(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    assert m.stamp == (1, 1)
    m.set_path(tmp_path / "other.jsonl")
    assert m.stamp == (0, 0)
    assert m.loaded is False


def test_relocate_keeps_the_stamp(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    moved = tmp_path / "moved.jsonl"
    p.rename(moved)
    m.relocate(moved)
    assert m.stamp == (1, 1)
    assert m.loaded is True
    with moved.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_turn_end_line()) + "\n")
    m.update()
    assert m.stamp == (2, 1)


def test_truncation_zeroes_the_stamp_then_recounts(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_plain_reply(), _turn_end_line(), _plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    assert m.stamp == (2, 2)
    _write(p, [_plain_reply()])  # shorter: rewritten from scratch
    m.update()
    assert m.stamp == (0, 1)
    assert m.loaded is True



def _task_notification(note=True, flag=None):
    content = (
        "<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n"
        "<summary>Agent \"Review\" is waiting on its own background work</summary>\n"
    )
    if note:
        content += (
            "<note>This agent stopped with background work of its own still running. It may "
            "resume on its own when that work completes or reports, and the same task-id "
            "notifies again if it does; the result below may be interim.</note>\n"
        )
    content += "<result>Not reported yet.</result>\n</task-notification>"
    line = {
        "type": "user",
        "isSidechain": False,
        "message": {"role": "user", "content": content},
        "origin": {"kind": "task-notification", "producer": "session-task"},
        "promptSource": "system",
        "turnOrigin": "task_notification",
    }
    if flag is not None:
        line["resultEndsInWaitingNote"] = flag
    return line


def _prompt(text="go on"):
    return {"type": "user", "isSidechain": False, "message": {"role": "user", "content": text}}


def _tool_result():
    return {
        "type": "user",
        "isSidechain": False,
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}],
        },
    }


def _append(p, lines):
    with p.open("a", encoding="utf-8") as fh:
        for line in lines:
            fh.write(json.dumps(line) + "\n")


def test_an_interim_wake_up_turn_is_marked(tmp_path):
    """Measured 2026-12-04: a background agent that stops with work of its
    own still running wakes its session with a task notification saying
    so; the agent answers and ends the turn."""
    p = tmp_path / "s.jsonl"
    _write(p, [_prompt(), _plain_reply(), _turn_end_line(),
               _task_notification(flag=True), _plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    assert m.stamp == (2, 2) and m.latest_turn_interim is True


def test_the_note_alone_marks_it_on_an_older_cli(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_task_notification(flag=None), _plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    assert m.latest_turn_interim is True


def test_a_final_task_notification_is_a_real_finish(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_task_notification(note=False), _plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    assert m.latest_turn_interim is False


def test_tool_results_keep_the_wake_up_turn_and_a_new_prompt_clears_it(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_task_notification(flag=True), _plain_reply(), _tool_result(), _plain_reply()])
    m = TranscriptModel(p)
    m.update()
    # The opener's mark, before the turn's end is read: an edge judged now
    # is judged the same as one after it.
    assert m.latest_turn_interim is True
    _append(p, [_turn_end_line()])
    m.update()
    assert m.latest_turn_interim is True
    _append(p, [_prompt()])
    m.update()
    assert m.latest_turn_interim is False  # a new turn is open
    _append(p, [_plain_reply(), _turn_end_line()])
    m.update()
    assert m.latest_turn_interim is False


def test_an_interim_notification_inside_an_open_turn_is_no_opener(tmp_path):
    """The agent starts a background agent and keeps working; the
    notification lands mid-turn. The person's run must still count."""
    p = tmp_path / "s.jsonl"
    _write(p, [_prompt(), _plain_reply(), _task_notification(flag=True), _plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    assert m.latest_turn_interim is False


def test_a_prompt_inside_a_wake_up_turn_makes_it_count(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_task_notification(flag=True), _plain_reply(), _prompt("and also"), _plain_reply()])
    m = TranscriptModel(p)
    m.update()
    assert m.latest_turn_interim is False


def test_an_interrupted_turn_leaves_no_turn_open(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_prompt(), _plain_reply(), _prompt("[Request interrupted by user]"),
               _task_notification(flag=True), _plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    assert m.latest_turn_interim is True


def test_the_note_inside_the_result_is_not_the_cli_s(tmp_path):
    """A final notification whose result quotes the phrase (a reviewer
    reading this very code) is a real finish."""
    line = _task_notification(note=False)
    line["message"]["content"] = line["message"]["content"].replace(
        "<result>Not reported yet.", "<result>It matches \"background work of its own still running\"."
    )
    p = tmp_path / "s.jsonl"
    _write(p, [line, _plain_reply(), _turn_end_line()])
    m = TranscriptModel(p)
    m.update()
    assert m.latest_turn_interim is False


# -- the open background tasks -----------------------------------------------


def _launch_line(result, **extra):
    """A tool's result as the CLI writes it, the launch in `toolUseResult`
    (shapes measured 2026-12-22 on CLI 2.1.352 through 2.1.355)."""
    line = _tool_result()
    line["toolUseResult"] = result
    line.update(extra)
    return line


def _shell(task_id="b1"):
    return _launch_line({"stdout": "", "backgroundTaskId": task_id, "backgroundOutputPath": "/x"})


def _agent(task_id="a1"):
    return _launch_line({"isAsync": True, "status": "async_launched", "agentId": task_id})


def _resumed(task_id="a1"):
    return _launch_line({"success": True, "resumedAgentId": task_id})


def _notice(task_id="a1", status="completed", note=False, result="Done."):
    text = f"<task-notification>\n<task-id>{task_id}</task-id>\n<status>{status}</status>\n"
    if note:
        text += "<note>This agent stopped with background work of its own still running.</note>\n"
    return text + f"<result>{result}</result>\n</task-notification>"


def _woken(text, **extra):
    """A notification that opens a turn: a `user` line of its own."""
    line = _prompt(text)
    line.update(origin={"kind": "task-notification"}, turnOrigin="task_notification")
    line.update(extra)
    return line


def _queued(text, **extra):
    """One that arrives inside an open turn: an attachment line, with
    neither a message nor `isMeta`."""
    return {
        "type": "attachment",
        "isSidechain": False,
        "attachment": {
            "type": "queued_command", "commandMode": "task-notification", "prompt": text, **extra,
        },
    }


def _stop_line(task_id="a1", name="TaskStop"):
    line = _plain_reply()
    line["message"]["content"].append(
        {"type": "tool_use", "id": "t9", "name": name, "input": {"task_id": task_id}}
    )
    return line


def _open(tmp_path, *lines):
    p = tmp_path / "tasks.jsonl"
    _write(p, list(lines))
    m = TranscriptModel(p)
    m.update()
    return m


@pytest.mark.parametrize(
    ("line", "kind"), [(_shell("x"), "shell"), (_agent("x"), "agent"), (_resumed("x"), "resumed")]
)
def test_a_launch_opens_a_background_task(tmp_path, line, kind):
    m = _open(tmp_path, _prompt(), line, _plain_reply(), _turn_end_line())
    assert m.open_background_tasks == 1 and m._open_tasks == {"x": kind}


def test_a_foreground_result_opens_nothing(tmp_path):
    m = _open(
        tmp_path,
        _tool_result(),
        _launch_line({"stdout": "ok", "backgroundTaskId": None}),
        _launch_line({"status": "completed", "agentId": "a1"}),  # an Agent run in the foreground
    )
    assert m.open_background_tasks == 0


@pytest.mark.parametrize(
    "end",
    [
        _woken(_notice()),
        _woken(_notice(status="failed")),
        _woken(_notice(status="stopped")),
        _woken(_notice(), turnOrigin=None),  # either field says what it is
        _woken(_notice(), origin=None),
        _woken(_notice(), queueTranscriptOnly=True),
        _queued(_notice()),
        _stop_line(),
    ],
)
def test_what_says_a_task_is_over_closes_it(tmp_path, end):
    m = _open(tmp_path, _agent("a1"), _shell("b1"), end)
    assert m._open_tasks == {"b1": "shell"}


@pytest.mark.parametrize(
    "interim",
    [
        _woken(_notice(), resultEndsInWaitingNote=True),
        _woken(_notice(note=True)),
        _queued(_notice(), resultEndsInWaitingNote=True),
        _queued(_notice(note=True)),
    ],
)
def test_an_interim_notification_leaves_the_task_open(tmp_path, interim):
    m = _open(tmp_path, _agent("a1"), interim)
    assert m.open_background_tasks == 1
    _append(m.path, [_woken(_notice())])  # the same task's own end
    m.update()
    assert m.open_background_tasks == 0


@pytest.mark.parametrize("wrap", [_woken, _queued])
def test_only_what_comes_before_the_result_is_read(tmp_path, wrap):
    """The result is the task's own words, which may quote anything."""
    quoting = _notice("a2", result="saw <task-id>a1</task-id>: background work of its own still running")
    m = _open(tmp_path, _agent("a1"), _agent("a2"), wrap(quoting))
    assert m._open_tasks == {"a1": "agent"}
    _append(m.path, [wrap("<task-notification><result><task-id>a1</task-id></result></task-notification>")])
    m.update()
    assert m._open_tasks == {"a1": "agent"}


def test_a_person_quoting_a_notification_closes_nothing(tmp_path):
    other = _queued(_notice())
    other["attachment"]["commandMode"] = "prompt"
    m = _open(tmp_path, _agent("a1"), _prompt(_notice()), other, _stop_line(name="TaskOutput"))
    assert m.open_background_tasks == 1


def test_an_agent_woken_again_is_open_again(tmp_path):
    m = _open(tmp_path, _agent("a1"), _woken(_notice()), _resumed("a1"))
    assert m._open_tasks == {"a1": "resumed"}


def test_a_subagents_own_lines_are_not_the_sessions_tasks(tmp_path):
    m = _open(tmp_path, {**_shell("b1"), "isSidechain": True}, _agent("a1"),
              {**_stop_line("a1"), "isSidechain": True}, {**_queued(_notice()), "isSidechain": True})
    assert m._open_tasks == {"a1": "agent"}


@pytest.mark.parametrize(
    "line",
    [
        _launch_line([{"backgroundTaskId": "b9"}]),
        _launch_line("Error: no such file"),
        _launch_line({"backgroundTaskId": 7}),
        _launch_line({"status": "async_launched"}),
        _launch_line({"status": "async_launched", "agentId": ["a9"]}),
        _launch_line({"resumedAgentId": {}}),
        _shell(""),
        _shell("x" * 65),
        {"type": "attachment"},
        {"type": "attachment", "attachment": None},
        {"type": "attachment", "attachment": "queued_command"},
        _queued(None),
        _queued(["<task-id>a1</task-id>"]),
        _queued("no id here"),
        _queued(_notice("x" * 65)),
        _woken(None),
        _woken("no id here"),
        {"type": "assistant"},
        {"type": "assistant", "message": {"content": None}},
        {"type": "assistant", "message": {"content": ["TaskStop"]}},
        _stop_line(7),
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "TaskStop"}]}},
    ],
)
def test_a_line_of_another_shape_changes_nothing_and_raises_nothing(tmp_path, line):
    m = _open(tmp_path, _agent("a1"))
    m._track_tasks(line)
    assert m._open_tasks == {"a1": "agent"}


def test_the_longest_id_is_kept_whole(tmp_path):
    m = _open(tmp_path, _shell("x" * 64))
    assert m.open_background_tasks == 1
    _append(m.path, [_queued(_notice("x" * 64))])
    m.update()
    assert m.open_background_tasks == 0


def test_the_open_tasks_are_bounded_and_the_oldest_goes(tmp_path):
    m = _open(tmp_path, *[_shell(f"b{n}") for n in range(256)])
    assert m.open_background_tasks == 256 and "b0" in m._open_tasks
    _append(m.path, [_shell("b256")])
    m.update()
    assert m.open_background_tasks == 256
    assert "b0" not in m._open_tasks and {"b1", "b256"} <= set(m._open_tasks)


def test_the_open_tasks_go_with_another_file_or_a_rewrite_and_stay_with_a_move(tmp_path):
    m = _open(tmp_path, _agent("a1"), _shell("b1"))
    moved = tmp_path / "moved.jsonl"
    m.path.rename(moved)
    m.relocate(moved)
    m.update()
    assert m.open_background_tasks == 2
    _write(moved, [_prompt()])  # shorter: rewritten from scratch
    m.update()
    assert m.open_background_tasks == 0
    _append(moved, [_agent("a1")])
    m.update()
    assert m.open_background_tasks == 1
    m.set_path(tmp_path / "other.jsonl")
    assert m.open_background_tasks == 0


def test_a_task_alone_is_no_change_to_draw(tmp_path):
    m = _open(tmp_path, _prompt())
    _append(m.path, [_shell("b1")])
    assert m.update() is False and m.open_background_tasks == 1
