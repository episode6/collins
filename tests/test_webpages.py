# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The web interface's pages of projects and sessions (`collins/webpages.py`):
dicts in, HTML out. Every title, preview, project and path in them is somebody
else's text. The certificate's and the pairing pages are in
tests/test_web_routes.py."""

import re
from html.parser import HTMLParser
from urllib.parse import unquote

import pytest

from collins import i18n, webpages

ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
LINK = "https://claude.ai/code/session_0123456789ab"

HOSTILE = [
    "<script>alert(1)</script>",
    "\"><img src=x onerror='alert(1)'>",
    "' onmouseover='alert(1)",
    "javascript:alert(1)",
    "</title></h1></main><form action=//evil.example>",
    "../../etc/passwd?x=1#y&amp;",
    "{count} %s {0.__class__}",
    "half a pair \ud800 \x00 \u202e",
    "Unread",
]


class Page(HTMLParser):
    """The tags of a page with their attributes, and its text."""

    def __init__(self, page):
        super().__init__()
        page.encode("utf-8")  # it can be sent
        self.tags, self.text = [], ""
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text += data

    def all(self, tag, name):
        return [attrs[name] for found, attrs in self.tags if found == tag and name in attrs]


def session(**kw):
    return {
        "id": ID,
        "title": "Fix the parser",
        "subtitle": "2h ago",
        "preview": "Please fix the parser",
        "running": False,
        "busy": False,
        "unread": False,
        "waiting": False,
        "link": "",
        "resumable": True,
        **kw,
    }


def a_group(*sessions, kind="proj", name="alpha", page=1, pages=1):
    return {
        "csrf": "ab",
        "kind": kind,
        "name": name,
        "page": page,
        "pages": pages,
        "sessions": list(sessions),
    }


def one(kind="proj", name="alpha", **kw):
    return {"csrf": "ab", "group": {"kind": kind, "name": name}, "session": session(**kw)}


def home(*groups, remote_control="on"):
    return {"csrf": "ab", "remote_control": remote_control, "groups": list(groups)}


def of(name="alpha", kind="proj", last="1h ago", running=0, unread=0):
    return {"kind": kind, "name": name, "last": last, "running": running, "unread": unread}


TAGS = {
    "html", "head", "meta", "title", "link", "body", "main", "h1", "nav", "a", "ul", "li", "span", "svg",
    "circle", "form", "input", "button", "p", "blockquote",
}  # fmt: skip


@pytest.mark.parametrize("text", HOSTILE)
def test_somebody_elses_text_is_text(text):
    shown = text.replace("\ud800", "?")
    pages = {
        "home": webpages.render_home(home(of(text, last=text)), "en"),
        "group": webpages.render_group(a_group(session(title=text, subtitle=text), name=text, pages=3), "en"),
        "session": webpages.render_session(one(name=text, title=text, subtitle=text, preview=text), "en"),
    }
    for which, html in pages.items():
        page = Page(html)
        assert {tag for tag, _attrs in page.tags} <= TAGS, which
        assert not any(name.startswith("on") or name == "style" for _t, attrs in page.tags for name in attrs)
        assert page.text.replace("\ufffd", "\x00").count(shown) >= 1, (which, page.text)
        assert all(href.startswith("/") for href in page.all("a", "href")), page.all("a", "href")
        ours = re.compile(r"/(logout|[ps]/[^/?#]+/(new|resume))")
        assert all(ours.fullmatch(action) for action in page.all("form", "action"))


@pytest.mark.parametrize("text", [*HOSTILE, "a/b", "é ü", "%2F", "*"])
def test_a_project_is_one_segment_of_an_address(text):
    path = webpages.group_path("proj", text)
    assert re.fullmatch(r"/p/[A-Za-z0-9_.~%-]+", path)
    assert unquote(path[3:], errors="surrogatepass") == text
    assert path in Page(webpages.render_home(home(of(text)), "en")).all("a", "href")
    assert f"{path}/new" in Page(webpages.render_group(a_group(name=text), "en")).all("form", "action")


def test_favorites_and_chats_are_no_project_of_that_name():
    assert webpages.group_path("fav", "") == "/favorites" and webpages.group_path("chats", "") == "/chats"
    for name in ("favorites", "Favorites", "chats", "Chats"):
        assert webpages.group_path("proj", name) == f"/p/{name}"
    page = Page(webpages.render_group(a_group(kind="chats", name=""), "en"))
    assert page.all("form", "action") == [] and "Chats" in page.text and "No sessions" in page.text
    assert "Favoriten" in Page(webpages.render_group(a_group(kind="fav", name=""), "de")).text
    # A name is not a string of ours to translate.
    assert "Favoriten" not in Page(webpages.render_group(a_group(name="Favorites"), "de")).text


def chips(html):
    return re.findall(r'<span class="chip (\w+)">.*?</svg>([^<]*)</span>', html)


@pytest.mark.parametrize(
    "flags, seen",
    [
        ({}, []),
        ({"running": True}, [("running", "Running")]),
        ({"running": True, "busy": True}, [("working", "Working")]),
        ({"unread": True}, [("unread", "Unread")]),
        ({"waiting": True}, [("waiting", "Waiting")]),
        (
            {"running": True, "busy": True, "unread": True, "waiting": True},
            [("working", "Working"), ("unread", "Unread"), ("waiting", "Waiting")],
        ),
    ],
)
def test_the_chips(flags, seen):
    assert chips(webpages.render_group(a_group(session(**flags)), "en")) == seen
    assert chips(webpages.render_session(one(**flags), "en")) == seen


def test_the_counts_of_a_group():
    page = webpages.render_home(home(of(running=2, unread=1), of("beta"), of("gamma", last="")), "en")
    assert chips(page) == [("running", "2 running"), ("unread", "1 unread")]
    assert "No sessions" in page


@pytest.mark.parametrize("render, model", [(webpages.render_group, a_group), (webpages.render_session, None)])
def test_the_link_or_resume_or_nothing(render, model):
    def shown(**kw):
        html = render(model(session(**kw)) if model else one(**kw), "en")
        page = Page(html)
        away = [attrs for tag, attrs in page.tags if tag == "a" and attrs["href"].startswith("http")]
        resumes = [action for action in page.all("form", "action") if action.endswith("/resume")]
        return away, resumes, page.text

    away, resumes, text = shown(running=True, link=LINK, resumable=False)
    assert away == [{"class": "row", "href": LINK, "target": "_blank", "rel": "noopener noreferrer"}]
    assert resumes == [] and "Open in Claude" in text and "no Remote Control link" not in text
    away, resumes, text = shown(running=True, resumable=False)
    assert away == [] and resumes == []
    assert ("no Remote Control link" in text) == (model is None)
    away, resumes, text = shown()
    assert away == [] and resumes == [f"/s/{ID}/resume"] and "no Remote Control link" not in text
    assert shown(resumable=False)[:2] == ([], [])


def test_every_form_has_the_devices_field():
    for html in (
        webpages.render_home(home(of()), "en"),
        webpages.render_group(a_group(session()), "en"),
        webpages.render_session(one(), "en"),
    ):
        page = Page(html)
        fields = [attrs for tag, attrs in page.tags if tag == "input"]
        assert len(fields) == len(page.all("form", "method")) >= 1
        assert all(field == {"type": "hidden", "name": "csrf", "value": "ab"} for field in fields)


def test_the_pages_of_a_long_list():
    def links(page, pages):
        html = webpages.render_group(a_group(session(), name="a b", page=page, pages=pages), "en")
        return [href for href in Page(html).all("a", "href") if "page=" in href], Page(html).text

    assert links(1, 1)[0] == [] and "Page" not in links(1, 1)[1]
    assert links(1, 3)[0] == ["/p/a%20b?page=2"] and "Page 1 of 3" in links(1, 3)[1]
    assert links(2, 3)[0] == ["/p/a%20b?page=1", "/p/a%20b?page=3"]
    assert links(3, 3)[0] == ["/p/a%20b?page=2"]


def test_the_banner_when_remote_control_is_off():
    def text(word):
        return Page(webpages.render_home(home(of(), remote_control=word), "en")).text

    end = "so sessions started here can't be opened in the Claude app."
    assert f"Remote Control isn't on at startup, {end} Turn it on with /config in Claude Code." in text("off")
    managed = text("off-managed")
    assert f"Remote Control at startup is switched off by this machine's managed settings, {end}" in managed
    assert "/config" not in managed  # which would not turn it on
    for word in ("on", "unset"):  # unset is not off: nobody here knows
        assert "Remote Control" not in text(word)


def test_a_session_leads_back_to_its_group():
    assert Page(webpages.render_session(one(name="a b"), "en")).all("a", "href") == ["/p/a%20b"]
    assert Page(webpages.render_session(one(kind="fav", name=""), "en")).all("a", "href") == ["/favorites"]
    assert "<blockquote>" not in webpages.render_session(one(preview=""), "en")


@pytest.mark.parametrize("lang", [code for code, _name in i18n.LANGUAGES if code])
def test_every_language_has_the_pages(lang):
    for html in (
        webpages.render_home(home(of(running=1, unread=1), remote_control="off"), lang),
        webpages.render_home(home(of(), remote_control="off-managed"), lang),
        webpages.render_group(a_group(session(running=True, link=LINK), pages=2), lang),
        webpages.render_session(one(), lang),
        webpages.render_coming({"back": "/p/a"}, lang),
    ):
        assert html.startswith("<!DOCTYPE html>") and f'<html lang="{lang}">' in html
        assert "style=" not in html and "<style" not in html and "<script" not in html
        assert re.findall(r"https?://[^/\"]+", html) in ([], ["https://claude.ai"])
        assert html.count("<h1>") == 1
