# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""A session's attachments as the web interface lists and serves them
(`service/webattachments.py`)."""

import json
from pathlib import Path

import pytest

from collins import attachrecords, remoteimages, webpages
from collins.service import blobs, webattachments
from collins.service.webattachments import Source, Transcripts, listed, ref, serve


def source(*seen, saved=(), live=True, path="", delivered=None, remote=None):
    return Source("s", attachrecords.to_records(saved), list(seen) if live else None, path,
                  delivered or blobs.DeliveredFiles(lambda fn, _name: None), remote)  # fmt: skip


def sent(path, **kw):
    return attachrecords.delivered(str(path), now=1.0, **kw)


def test_what_is_saved_and_what_the_transcript_names_are_one_list(tmp_path):
    old, new, struck = (tmp_path / name for name in ("old.png", "new.txt", "struck.png"))
    for one in (old, new, struck):
        one.write_text("x")
    hidden = attachrecords.strike({str(struck): sent(struck)}, {str(struck)})[str(struck)]
    found = source(sent(new), sent(struck), saved=[sent(old, caption="A caption"), hidden])
    rows = {row["name"]: row for row in listed(found, Transcripts())}
    assert rows.keys() == {"old.png", "new.txt"} and rows["old.png"]["label"] == "A caption"
    assert serve(found, Transcripts(), ref(str(struck)), False, None).status == 404


def test_a_transcript_is_read_once_for_each_version_of_it(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("x")
    call = {"type": "tool_use", "name": "SendUserFile", "input": {"files": [str(tmp_path / "a.txt")]}}
    line = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [call]}}) + "\n"
    path = tmp_path / "t.jsonl"
    path.write_text(line)
    held = Transcripts()
    found = source(live=False, path=str(path))
    assert [row["name"] for row in listed(found, held)] == ["a.txt"]
    with monkeypatch.context() as patched:
        patched.setattr(webattachments, "TranscriptModel", None)
        assert len(listed(found, held)) == 1
    path.write_text("{}\n")
    assert listed(found, held) == []
    assert listed(source(live=False, path=str(tmp_path / "none")), held) == []


def test_what_is_gone_too_large_or_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(webattachments, "SIZE_MAX", 10)
    files = [tmp_path / name for name in ("gone.txt", "large.txt", "dir.txt", "ok.bin")]
    for one in files:
        one.write_bytes(b"\0" * 5)
    seen = [sent(one) for one in files]
    files[0].unlink()
    files[1].write_bytes(b"x" * 11)
    files[2].unlink()
    files[2].mkdir()
    found = source(*seen)
    states = {row["name"]: row["state"] for row in listed(found, Transcripts())}
    assert states == {"gone.txt": "gone", "large.txt": "large", "dir.txt": "gone", "ok.bin": "file"}
    served = [serve(found, Transcripts(), ref(one.key), False, None).status for one in seen]
    assert served == [404, 404, 404, 200]
    page = webpages.render_attachments(
        {"id": "s", "title": "t", "attachments": listed(found, Transcripts())}, "en"
    )
    assert page.count("No longer there") == 2 and page.count("Too large") == 1
    assert page.count("download=1") == 2


def test_a_link_put_there_later_leads_nowhere(tmp_path):
    secret, file, picture = (tmp_path / name for name in ("secret", "a.txt", "a.png"))
    secret.write_text("secret")
    file.write_text("mine")
    picture.write_text("mine")
    found = source(sent(file), sent(picture))
    listed(found, Transcripts())
    for one in (file, picture):
        one.unlink()
        one.symlink_to(secret)
        assert serve(found, Transcripts(), ref(str(one)), False, None).status == 404
    assert "shown" not in {row["state"] for row in listed(found, Transcripts())}


@pytest.mark.parametrize(
    "head, text",
    [(b"", True), ("né".encode(), True), ("né".encode()[:-1], True), (b"a\0", False), (b"\xff\xfe", False)],
)
def test_text_is_what_reads_as_text(head, text):
    assert webattachments._is_text(head) is text


@pytest.mark.parametrize(
    "asked, span",
    [
        (None, None),
        ("bytes=0-", (0, 3)),
        ("bytes=0-1", (0, 1)),
        ("bytes=8-", (8, 9)),
        ("bytes=8-99", (8, 9)),
        ("bytes=-2", (8, 9)),
        ("bytes=-99", (0, 3)),
        ("bytes=10-", (10, -1)),
        ("bytes=-0", (10, -1)),
        ("bytes=3-1", None),
        ("bytes=-", None),
        ("bytes=0-1,4-5", None),
        ("lines=0-1", None),
        ("bytes=" + "9" * 30 + "-", None),
    ],
)
def test_a_range(monkeypatch, asked, span):
    monkeypatch.setattr(webattachments, "PART_MAX", 4)
    assert webattachments._span(asked, 10) == span


def test_a_name_is_nothing_but_a_name():
    said = webattachments._disposition("inline", 'a"\r\nX: y;é\\.txt')
    assert "\r" not in said and "\n" not in said and said.count('"') == 2 and said.isascii()


def test_a_web_picture_is_fetched_by_the_service(tmp_path):
    class Remote:
        file = None

        def cached(self, _url):
            return self.file

        def download(self, _url):
            raise remoteimages.FetchError("no")

    remote = Remote()
    one = attachrecords.sighting("http://localhost:8000/plot", source=attachrecords.LIGHTBOX, now=1.0)
    found = source(one, remote=remote)
    [row] = listed(found, Transcripts())
    assert (row["from"], row["state"], row["size"]) == ("localhost", "shown", None)
    assert serve(found, Transcripts(), row["ref"], False, None).status == 502
    remote.file = Path(tmp_path / "abc.png")
    remote.file.write_bytes(b"png")
    served = serve(found, Transcripts(), row["ref"], False, None)
    assert (served.status, served.content_type, served.data) == (200, "image/png", b"png")
    assert 'filename="plot.png"' in served.headers["Content-Disposition"]


def test_a_record_that_makes_no_sense_costs_no_other_row(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    record = {**attachrecords.to_record(sent(tmp_path / "a.txt")), "last": 1e18}
    bad = attachrecords.sighting("http://[::1", source=attachrecords.LIGHTBOX, now=1.0)
    found = source(bad, saved=attachrecords.from_records([record]))
    rows = {row["name"]: row for row in listed(found, Transcripts())}
    assert len(rows) == 2 and (rows["a.txt"]["when"], rows["a.txt"]["state"]) == ("", "shown")
    assert "gone" in {row["state"] for row in rows.values()}


def test_what_is_resolved_is_held_with_no_thread():
    held = blobs.DeliveredFiles(lambda _fn, _name: 1 / 0)
    assert held.resolved("s", "/x/../a") == "/a" and held.paths("s") == {"/a"}
    for number in range(blobs.REGISTRY_SESSIONS):
        held.resolved(f"s{number}", "/a")
    assert held.paths("s") == frozenset()
