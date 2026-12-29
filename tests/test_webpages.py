# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The web interface's pages of projects and sessions (`collins/webpages.py`):
dicts in, HTML out. Every title, preview, project and path in them is somebody
else's text. The certificate's and the pairing pages are in
tests/test_web_routes.py."""

import ast
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

import pytest

from collins import i18n, prstatus, webpages
from collins.webprmarks import OCTICONS

DRAFT = "draft-0123456789abcdef"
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
        "interrupted": False,
        "link": "",
        "resumable": True,
        "prs": [],
        "pr_state": None,
        "pr_badge": None,
        **kw,
    }


def a_pr(number=55, **kw):
    return {
        "url": f"https://github.com/o/r/pull/{number}",
        "slug": f"o/r#{number}",
        "title": "Add the thing",
        "state": "OPEN",
        "badge": "failed",
        "standing": [("Open pull request", {})],
        "checks": [("{n} passed", {"n": 3}), ("{n} failed", {"n": 1})],
        **kw,
    }


def a_model(model_id="claude-opus-9", label="Opus 9", efforts=("low", "high"), own_effort="high"):
    return {"id": model_id, "label": label, "efforts": efforts, "own_effort": own_effort}


def a_form(**kw):
    return {
        "prompt": "",
        "notice": None,
        "own_model": a_model(""),
        "families": [
            {"name": "Opus", "models": [a_model(), a_model("claude-opus-8", "Opus 8", None, "")]},
            {"name": "Haiku", "models": [a_model("claude-haiku-9", "Haiku 9", (), "")]},
        ],
        "model": "",
        "effort": "",
        "boxes": {"sandboxed": True, "worktree": False, "trust": False},
        "touched": {"sandbox": False, "worktree": False},
        "untrusted": "This folder isn't trusted yet",
        "draft": "",
        "base": "",
        "unsaved": None,
        "once": "cd",
        **kw,
    }


def launched(state, name="alpha", kind="proj", **kw):
    return {
        "csrf": "ab", "group": {"kind": kind, "name": name}, "state": state, "text": None, "link": "",
        "slow": False, "kept": None, "session": "", "remote_control": "on", "resumed": False,
        "prompt": "", **kw,
    }  # fmt: skip


def adding(**kw):
    return {"csrf": "ab", "path": "", "trust": False, "notice": None, **kw}


def a_group(
    *sessions, kind="proj", name="alpha", page=1, pages=1, form=None, drafts=(), kept="", button=False
):
    """*button*: the page of a group where something runs, with no form."""
    return {
        "csrf": "ab",
        "kind": kind,
        "name": name,
        "page": page,
        "pages": pages,
        "sessions": list(sessions),
        "form": None if button or kind == "fav" else form or a_form(),
        "drafts": list(drafts),
        "kept": kept,
    }


def deleting(kind="proj", name="alpha", **kw):
    group = {"kind": kind, "name": name}
    return {"csrf": "ab", "group": group, "id": DRAFT, "text": "Fix it", "base": "b1", "changed": False, **kw}


def one(kind="proj", name="alpha", **kw):
    return {"csrf": "ab", "group": {"kind": kind, "name": name}, "session": session(**kw)}


def home(*groups, remote_control="on"):
    return {"csrf": "ab", "remote_control": remote_control, "groups": list(groups)}


def of(name="alpha", kind="proj", last="1h ago", running=0, unread=0, busy=False):
    facts = {"running": running, "unread": unread, "busy": busy}
    return {"kind": kind, "name": name, "last": last, **facts}


SCRIPTS = [{"src": f"/static/{name}.js", "defer": None} for name in ("newsession", "opened")]
TAGS = {
    "html", "head", "meta", "title", "link", "body", "main", "h1", "nav", "a", "ul", "li", "span", "svg",
    "circle", "path", "img", "form", "input", "button", "p", "blockquote", "h2", "label", "textarea",
    "select", "optgroup", "option", "div", "script", "noscript",
}  # fmt: skip


@pytest.mark.parametrize("text", HOSTILE)
def test_somebody_elses_text_is_text(text):
    shown = text.replace("\ud800", "?")
    pages = {
        "home": webpages.render_home(home(of(text, last=text), {**of(text), "icon": text}), "en"),
        "group": webpages.render_group(a_group(session(title=text, subtitle=text), name=text, pages=3), "en"),
        "session": webpages.render_session(one(name=text, title=text, subtitle=text, preview=text), "en"),
        "form": webpages.render_group(
            a_group(
                form=a_form(
                    prompt=text,
                    notice=("{level}: {it}", {"it": text, "level": "low"}),
                    families=[{"name": text, "models": [a_model(text, text, (text,), "")]}],
                    own_model=a_model("", text),
                )
            ),
            "en",
        ),
        "a row's mark": webpages.render_group(a_group(session(title=text, prs=[a_pr(slug=text)])), "en"),
        "drafts": webpages.render_group(
            a_group(name=text, drafts=[{"id": DRAFT, "text": text}], form=a_form(unsaved=(text, {}))), "en"
        ),
        "delete": webpages.render_delete_draft(deleting(name=text, text=text), "en"),
        "launch": webpages.render_launch(launched("failed", text, text=(text, {}), session=ID), "en"),
        "lost": webpages.render_launch(
            launched("failed", text=("no", {}), kept=False, prompt=text, session=ID), "en"
        ),
        "unsent": webpages.render_unsent({"csrf": "ab", "prompt": text}, "en"),
        "add": webpages.render_add_project(adding(path=text, notice=(text, {})), "en"),
    }
    for which, html in pages.items():
        page = Page(html)
        assert {tag for tag, _attrs in page.tags} <= TAGS, which
        scripts = [attrs for tag, attrs in page.tags if tag == "script"]
        assert scripts == [one for one in SCRIPTS if one in scripts], which  # each once at most
        assert page.all("meta", "http-equiv") == []
        assert not any(name.startswith("on") or name == "style" for _t, attrs in page.tags for name in attrs)
        assert page.text.replace("\ufffd", "\x00").count(shown) >= 1, (which, page.text)
        assert all(href.startswith("/") for href in page.all("a", "href")), page.all("a", "href")
        ours = re.compile(r"/(logout|projects/new|[ps]/[^/?#]+/(new|resume)|drafts/[^/?#]+/delete)")
        assert all(ours.fullmatch(action) for action in page.all("form", "action"))


@pytest.mark.parametrize("text", [*HOSTILE, "a/b", "é ü", "%2F", "*"])
def test_a_project_is_one_segment_of_an_address(text):
    path = webpages.group_path("proj", text)
    assert re.fullmatch(r"/p/[A-Za-z0-9_.~%-]+", path)
    assert unquote(path[3:], errors="surrogatepass") == text
    assert path in Page(webpages.render_home(home(of(text)), "en")).all("a", "href")
    assert f"{path}/new" in Page(webpages.render_group(a_group(name=text), "en")).all("form", "action")


def test_a_group_has_its_picture_on_the_list_and_over_its_page():
    """A project's own where it has one, asked for by its version; else the one
    of its kind, which is drawn in the page and asks for nothing."""
    name = "a b/<c>"
    special = [{**of(""), "kind": kind} for kind in ("chats", "fav")]
    groups = [{**of(name), "icon": "0123abcd"}, of("beta"), *special]
    src = "/p/a%20b%2F%3Cc%3E/icon?v=0123abcd"
    assert webpages.icon_path(name, "0123abcd") == src
    listed = Page(webpages.render_home(home(*groups), "en"))
    assert listed.all("img", "src") == [src] and listed.all("img", "alt") == [""]
    assert listed.all("img", "loading") == ["lazy"]
    drawn = [attrs["d"] for tag, attrs in listed.tags if tag == "path"]
    assert drawn == [webpages.GROUP_ICONS[kind] for kind in ("proj", "chats", "fav")]
    page = webpages.render_group({**a_group(name=name), "icon": "0123abcd"}, "en")
    assert Page(page).all("img", "src") == [src]
    assert re.search(r'<h1><img class="icon" [^>]*>a b/&lt;c&gt;</h1>', page) and "lazy" not in page
    assert "<title>a b/&lt;c&gt; · Collins</title>" in page
    plain = webpages.render_group(a_group(), "en")
    assert not Page(plain).all("img", "src") and "<h1><svg " in plain
    assert "<title>alpha · Collins</title>" in plain


def test_favorites_and_chats_are_no_project_of_that_name():
    assert webpages.group_path("fav", "") == "/favorites" and webpages.group_path("chats", "") == "/chats"
    for name in ("favorites", "Favorites", "chats", "Chats"):
        assert webpages.group_path("proj", name) == f"/p/{name}"
    page = Page(webpages.render_group(a_group(kind="chats", name=""), "en"))
    assert page.all("form", "action") == ["/chats/new"] and "New chat" in page.text
    assert "Chats" in page.text and "No sessions" in page.text
    page = Page(webpages.render_group(a_group(kind="fav", name=""), "en"))
    assert page.all("form", "action") == [] and page.all("script", "src") == []
    assert "Favoriten" in Page(webpages.render_group(a_group(kind="fav", name=""), "de")).text
    # A name is not a string of ours to translate.
    assert "Favoriten" not in Page(webpages.render_group(a_group(name="Favorites"), "de")).text


def chips(html):
    return re.findall(r'<span class="chip (\w+)">.*?</svg>([^<]*)</span>', html)


@pytest.mark.parametrize(
    "flags, seen",
    [
        ({}, []),
        ({"running": True}, []),
        ({"interrupted": True}, [("interrupted", "Interrupted")]),
        ({"running": True, "interrupted": True}, [("interrupted", "Interrupted")]),
        ({"running": True, "busy": True}, [("working", "Working")]),
        ({"unread": True}, [("unread", "Unread")]),
        ({"waiting": True}, [("waiting", "Waiting")]),
        (
            {"running": True, "busy": True, "interrupted": True, "unread": True, "waiting": True},
            [("working", "Working"), ("unread", "Unread"), ("waiting", "Waiting")],
        ),
    ],
)
def test_the_chips(flags, seen):
    assert chips(webpages.render_group(a_group(session(**flags)), "en")) == seen
    assert chips(webpages.render_session(one(**flags), "en")) == seen


def test_a_row_has_one_mark_for_its_pull_requests():
    prs = [a_pr(54, state="MERGED", standing=[("Merged pull request", {})], checks=[]), a_pr(55)]
    marked = session(prs=prs, pr_state="OPEN", pr_badge="failed")
    html = webpages.render_group(a_group(marked, session()), "en")
    [mark] = re.findall(r'<span class="titled">(<svg class="pr-mark".*?</svg>)<span class="name">', html)
    assert re.findall(r'<path class="([^"]*)"', mark) == ["pr-green", "pr-red"]
    assert 'aria-label="o/r#54 Merged pull request, o/r#55 Open pull request 3 passed 1 failed"' in mark
    assert "github.com" not in html  # its page has the links
    unknown = webpages.render_group(a_group(session(prs=[a_pr()])), "en")
    assert re.findall(r'<path class="([^"]*)"', unknown) == ["pr-grey"]


def test_a_sessions_page_links_to_every_pull_request():
    html = webpages.render_session(one(prs=[a_pr(54), a_pr(55, title="", checks=[], badge=None)]), "en")
    page = Page(html)
    away = [attrs for tag, attrs in page.tags if tag == "a" and attrs["href"].startswith("http")]
    assert [one["href"] for one in away] == [a_pr(54)["url"], a_pr(55)["url"]]
    assert all(one["target"] == "_blank" and "noopener" in one["rel"] for one in away)
    for text in ("Pull requests", "Add the thing", "o/r#54", "3 passed, 1 failed", "Pull request", "o/r#55"):
        assert f">{text}<" in html
    assert "Pull requests" not in webpages.render_session(one(), "en")
    hostile = Page(webpages.render_session(one(prs=[a_pr(title=HOSTILE[1], slug=HOSTILE[0])]), "en"))
    assert HOSTILE[1] in hostile.text and HOSTILE[0] in hostile.text
    assert not hostile.all("img", "src") and not hostile.all("script", "src")


def test_the_marks_are_the_windows():
    """The same drawings, in the same colors."""
    here = Path(webpages.__file__).parent
    icons = here.parent / "data/icons/hicolor/scalable/actions"
    for name, (size, path) in OCTICONS.items():
        svg = (icons / f"{name}-symbolic.svg").read_text(encoding="utf-8")
        assert f'viewBox="0 0 {size} {size}"' in svg and re.findall(r'<path d="([^"]*)"', svg) == [path], name
    tree = ast.parse((here / "prmenu.py").read_text(encoding="utf-8"))
    tables = {
        node.targets[0].id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }
    shades = ast.literal_eval(tables["MARK_COLORS"])
    classes = ast.literal_eval(tables["MARK_CLASS_COLORS"])
    badges = {
        getattr(prstatus, key.id): ast.literal_eval(value)
        for key, value in zip(tables["_BADGE_ICONS"].keys, tables["_BADGE_ICONS"].values, strict=True)
    }
    states = {**ast.literal_eval(tables["_BASE_ICONS"]), None: ast.literal_eval(tables["_BASE_FALLBACK"])}
    light, dark = webpages.CSS.split("@media (prefers-color-scheme: dark)")
    for ours, theirs in (
        ({**webpages.PR_STATES, None: webpages.PR_STATE_UNKNOWN}, states),
        (webpages.PR_BADGES, badges),
    ):
        assert ours.keys() == theirs.keys()
        for key, (icon, color) in ours.items():
            name, css_class = theirs[key]
            assert name == f"{icon}-symbolic", key
            assert f".{color} {{ fill: var(--{color}); }}" in webpages.CSS
            for css, is_dark in ((light, False), (dark, True)):
                assert f"--{color}: {shades[is_dark][classes[css_class]]};" in css, (key, is_dark)


def test_work_wears_the_barber_pole():
    """A row of either list, and only while something works in it."""

    def rows(html):
        return re.findall(r'<li class="(item[^"]*)">', html)

    runs = {"running": True, "resumable": False}
    works = {**runs, "busy": True}
    page = a_group(session(**works), session(**works, link=LINK), session(**runs), session())
    assert rows(webpages.render_group(page, "en")) == ["item busy", "item busy", "item", "item ended"]
    groups = home(of(running=2, busy=True), of("beta", running=1), of("gamma"))
    page = webpages.render_home(groups, "en")
    assert rows(page) == ["item busy", "item", "item"]
    assert chips(page) == [("running", "2 open"), ("working", "Working"), ("running", "1 open")]


@pytest.mark.parametrize(
    "flags, look",
    [
        ({}, "item"),
        ({"unread": True}, "item unseen"),
        ({"unread": True, "interrupted": True}, "item interrupted"),
        ({"unread": True, "interrupted": True, "busy": True}, "item busy"),
        ({"running": False}, "item ended"),
        ({"running": False, "unread": True}, "item ended unseen"),
        ({"running": False, "unread": True, "interrupted": True}, "item ended interrupted"),
    ],
)
def test_the_bar_says_what_the_guide_line_does(flags, look):
    html = webpages.render_group(a_group(session(**{"running": True, **flags})), "en")
    assert re.findall(r'<li class="(item[^"]*)">', html) == [look]


def test_the_bars_colors_are_the_sidebars():
    app = (Path(webpages.__file__).parent / "app.py").read_text(encoding="utf-8")
    for ours, theirs in (("unseen", "unread"), ("interrupted", "interrupted")):
        [color] = re.findall(rf"row\.session-child\.{theirs} \{{ border-left-color: (#\w+); \}}", app)
        rule = f".item.{ours} {{ border-left-color: {color}; }}"
        # After the ended row's, which is as specific and takes every side away.
        assert rule in webpages.CSS.split(".item.ended { border-color: transparent;")[1]


def test_what_does_not_run_is_as_dim_as_in_the_sidebar():
    app = (Path(webpages.__file__).parent / "app.py").read_text(encoding="utf-8")
    [dim] = re.findall(r":not\(\.running\) \.session-title \{\s*(opacity: [\d.]+;)", app)
    [rule] = re.findall(r"\.item\.ended \.name[^{]*\{[^}]*\}", webpages.CSS)
    assert dim in rule


def test_the_pole_is_the_sidebars():
    """The same blues, slant, period and pace, and still for who asks for that."""
    app = (Path(webpages.__file__).parent / "app.py").read_text(encoding="utf-8")
    stripes = re.search(r"repeating-linear-gradient\(135deg,.*?\);", webpages.CSS, re.S)[0]
    assert " ".join(stripes.split()) in " ".join(app.split())
    pace = "animation: barber-pole 900ms linear infinite;"
    assert pace in webpages.CSS and pace in app
    still = webpages.CSS.split("@media (prefers-reduced-motion: reduce) {")[1].split("\n}")[0]
    assert ".item.busy { animation: none; }" in still


def test_the_counts_of_a_group():
    page = webpages.render_home(home(of(running=2, unread=1), of("beta"), of("gamma", last="")), "en")
    assert chips(page) == [("running", "2 open"), ("unread", "1 unread")]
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
    kind = "open" if model else "row"  # the whole row of a list
    tells = {"data-opened": f"/s/{ID}/opened", "data-csrf": "ab"}  # `OPENED_JS`'
    assert away == [
        {"class": kind, "href": LINK, "target": "_blank", "rel": "noopener noreferrer", **tells}
    ]
    assert resumes == [] and "no Remote Control link" not in text
    assert ("Details" if model else "Open in Claude") in text
    away, resumes, text = shown(running=True, resumable=False)
    assert away == [] and resumes == []
    assert ("no Remote Control link" in text) == (model is None)
    away, resumes, text = shown()
    assert away == [] and resumes == [f"/s/{ID}/resume"] and "no Remote Control link" not in text
    assert shown(resumable=False)[:2] == ([], [])


@pytest.mark.parametrize(
    "kind, name, new, label",
    [("proj", "a b", "/p/a%20b?new=1", "New session"), ("chats", "", "/chats?new=1", "New chat")],
)
def test_a_button_for_the_form_then_the_sessions_in_their_order(kind, name, new, label):
    runs = [session(running=True, link=LINK, resumable=False), session(running=True, resumable=False)]
    rows = [{"id": DRAFT, "text": "Fix"}]

    def shown(*sessions, **kw):
        html = webpages.render_group(a_group(*sessions, kind=kind, name=name, drafts=rows, **kw), "en")
        return html, Page(html)

    html, page = shown(runs[0], session(), runs[1], button=True)
    links = page.all("a", "href")
    assert links == ["/", new, *links[2:4], LINK, f"/s/{ID}", f"/s/{ID}", f"/s/{ID}"]
    assert DRAFT in links[2] and label in page.text and 'id="new"' not in html and "newsession.js" not in html
    assert re.findall("<h2>(.*?)</h2>", html) == ["Drafts", "Sessions"]
    html, page = shown(*runs, session(), button=True, page=2, pages=3)
    links = page.all("a", "href")
    assert new in links and [one.partition("?")[2] for one in links[-2:]] == ["page=1", "page=3"]
    assert re.findall("<h2>(.*?)</h2>", html) == ["Drafts", "Sessions"]
    html, page = shown(*runs)  # the form that was asked for
    assert re.findall("<h2>(.*?)</h2>", html) == [label, "Drafts", "Sessions"]
    assert new not in page.all("a", "href") and 'id="new"' in html


def test_favorites_that_run_have_no_button():
    html = webpages.render_group(a_group(session(running=True), session(), kind="fav", name=""), "en")
    assert re.findall("<h2>(.*?)</h2>", html) == [] and "new=1" not in html


def test_every_form_has_the_devices_field():
    for html in (
        webpages.render_home(home(of()), "en"),
        webpages.render_group(a_group(session()), "en"),
        webpages.render_session(one(), "en"),
        webpages.render_add_project(adding(), "en"),
        webpages.render_delete_draft(deleting(), "en"),
    ):
        forms = re.findall(r"<form [^>]*method=\"post\"[^>]*>(.*?)</form>", html, re.DOTALL)
        assert len(forms) == html.count("<form") >= 1
        for form in forms:
            assert form.count('name="csrf"') == form.count('type="hidden" name="csrf" value="ab">') == 1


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


def test_an_attachments_words_are_text():
    row = {"ref": "0" * 32, "when": "1h ago", "size": 1_250_000, "state": "shown"}
    rows = [{**row, "name": HOSTILE[0], "label": HOSTILE[1], "from": HOSTILE[0], "state": state}
            for state in ("shown", "file", "large", "gone")]  # fmt: skip
    page = webpages.render_attachments({"id": "s", "title": HOSTILE[1], "attachments": rows}, "en")
    own = f"/s/s/attachments/{'0' * 32}"
    saved = f"{own}?download=1"
    assert Page(page).all("a", "href") == ["/s/s", own, saved, saved, saved]
    assert HOSTILE[0] not in page and HOSTILE[1] not in page and page.count("1.2 MB") == 4


def test_a_session_leads_back_to_its_group():
    assert Page(webpages.render_session(one(name="a b"), "en")).all("a", "href")[0] == "/p/a%20b"
    assert Page(webpages.render_session(one(kind="fav", name=""), "en")).all("a", "href")[0] == "/favorites"
    assert "<blockquote>" not in webpages.render_session(one(preview=""), "en")


@pytest.mark.parametrize("lang", [code for code, _name in i18n.LANGUAGES if code])
def test_every_language_has_the_pages(lang):
    for html in (
        webpages.render_home(home(of(running=1, unread=1), remote_control="off"), lang),
        webpages.render_home(home(of(), remote_control="off-managed"), lang),
        webpages.render_group(a_group(session(running=True, link=LINK), pages=2), lang),
        webpages.render_session(one(), lang),
        webpages.render_group(a_group(drafts=[{"id": DRAFT, "text": ""}], kept="moved"), lang),
        webpages.render_delete_draft(deleting(changed=True), lang),
        webpages.render_unsent({"csrf": "ab", "prompt": "x"}, lang),
        webpages.render_add_project(adding(notice=("This folder isn't trusted yet", {})), lang),
        webpages.render_launch(launched("failed", text=("no", {}), kept=True), lang),
        webpages.render_launch(launched("failed", text=("no", {}), kept=False, prompt="x"), lang),
        webpages.render_launch(launched("starting", slow=True, resumed=True), lang),
        *(
            webpages.render_launch(launched(state, slow=slow, remote_control="unset", link=LINK), lang)
            for state in ("queued", "starting", "running", "link")
            for slow in (False, True)
        ),
    ):
        assert html.startswith("<!DOCTYPE html>") and f'<html lang="{lang}">' in html
        assert "style=" not in html and "<style" not in html
        ours = [html.count(f'<script src="{one["src"]}" defer></script>') for one in SCRIPTS]
        assert html.count("<script") == sum(ours) and max(ours) <= 1
        assert ours[1] == ("data-opened=" in html)
        assert re.findall(r"https?://[^/\"]+", html) in ([], ["https://claude.ai"])
        assert html.count("<h1>") == 1


# -- the New session form (§3.8) ----------------------------------------------------------------


def options(html, name):
    """The options of a picker, by value: its attributes and its text."""
    [inner] = re.findall(rf'<select id="{name}".*?</select>', html, re.DOTALL)
    found = {}
    for attrs, text in re.findall(r"<option([^>]*)>([^<]*)</option>", inner):
        [(_tag, named)] = Page(f"<option{attrs}>").tags
        found[named["value"]] = {**named, "text": text}
    return found


def test_the_models_say_what_the_effort_list_needs():
    html = webpages.render_group(a_group(form=a_form()), "en")
    models = options(html, "model")
    assert list(models) == ["", "claude-opus-9", "claude-opus-8", "claude-haiku-9"]
    assert models[""]["text"] == "Default (Opus 9)" and models[""]["data-efforts"] == "low high"
    assert models["claude-opus-9"]["data-default-effort"] == "high"
    assert "data-efforts" not in models["claude-opus-8"]  # nobody can say
    assert models["claude-haiku-9"]["data-efforts"] == ""  # none at all
    assert "data-default-effort" not in models["claude-haiku-9"]
    assert Page(html).all("optgroup", "label") == ["Opus", "Haiku"]


@pytest.mark.parametrize(
    "model, own, marked",
    [
        ("", "Default (High)", ["medium", "xhigh", "max"]),
        ("claude-opus-9", "Default (High)", ["medium", "xhigh", "max"]),
        ("claude-opus-8", "Default", []),
        ("claude-haiku-9", "Default", ["low", "medium", "high", "xhigh", "max"]),
    ],
)
def test_with_no_script_the_levels_a_model_does_not_take_say_so(model, own, marked):
    efforts = options(webpages.render_group(a_group(form=a_form(model=model, effort="low")), "en"), "effort")
    assert efforts[""]["text"] == own and efforts["low"]["selected"] is None
    names = {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "Extra high", "max": "Max"}
    for level, name in names.items():
        assert efforts[level]["data-label"] == name
        assert efforts[level]["text"] == (f"{name} (not for this model)" if level in marked else name)


def test_the_form_as_it_was_sent():
    form = a_form(prompt="\n two\nlines ", model="claude-opus-9", effort="high", boxes={"trust": True})
    form["notice"] = ("{model} doesn't take {level} effort", {"model": "Opus 9", "level": "xhigh"})
    html = webpages.render_group(a_group(form=form), "en")
    assert "Opus 9 doesn&#x27;t take Extra high effort" in html
    # A browser drops one newline.
    # Nor does it cut a paste, which it would say nothing of.
    assert 'autocomplete="off" required>\n\n two\nlines </textarea>' in html and "maxlength" not in html
    assert options(html, "model")["claude-opus-9"]["selected"] is None
    assert "This folder isn't trusted yet" in Page(html).text
    refused = a_form(notice=("This folder isn't trusted yet", {}))
    assert "isn&#x27;t trusted" not in webpages.render_group(a_group(form=a_form(untrusted="")), "en")
    assert Page(webpages.render_group(a_group(form=refused), "en")).text.count("trusted yet") == 1
    inputs = [attrs for tag, attrs in Page(html).tags if tag == "input"]
    boxes = {attrs["name"]: "checked" in attrs for attrs in inputs if attrs["type"] == "checkbox"}
    assert boxes == {"trust": True}
    sent = {attrs["name"]: attrs["value"] for attrs in inputs if attrs["type"] == "hidden"}
    assert sent == {
        "csrf": "ab", "once": "cd", "boxes": "trust", "project": "alpha", "draft": "", "base": "",
        "sandbox_touched": "", "worktree_touched": "",
    }  # fmt: skip


def test_a_draft_in_its_form():
    form = a_form(prompt="Fix it", draft=DRAFT, base="b1", touched={"sandbox": True, "worktree": False})
    html = webpages.render_group(a_group(form=form, name="é"), "en")
    sent = {attrs["name"]: attrs["value"] for tag, attrs in Page(html).tags if attrs.get("type") == "hidden"}
    assert (sent["draft"], sent["base"], sent["project"]) == (DRAFT, "b1", "é") and "chats" not in sent
    assert (sent["sandbox_touched"], sent["worktree_touched"]) == ("1", "")
    [attrs] = [attrs for tag, attrs in Page(html).tags if attrs.get("id") == "new"]
    assert (attrs["autocomplete"], attrs["data-here"]) == ("off", "/p/%C3%A9")
    assert "data-unsaved" not in attrs
    assert "data-unsaved" in webpages.render_group(a_group(form=a_form(unsaved=("no", {}))), "en")
    html = webpages.render_group(a_group(form=form, kind="chats", name=""), "en")
    assert '<input type="hidden" name="chats" value="1">' in html and 'name="project"' not in html
    # With no script there is a button, and the page it leads to says what came of it.
    assert re.search(r'<noscript><button [^>]*formaction="/drafts/save-form" formnovalidate>', html)


@pytest.mark.parametrize("kept", ["", "saved", *webpages.KEPT, "<b>", "draft"])
def test_what_became_of_what_was_written(kept):
    def lines(form):
        html = webpages.render_group(a_group(form=form, kept=kept), "en")
        line = re.search(r'id="saved"[^>]*>(.*?)</p>', html)[1]
        return line, re.search(r'id="told"([^>]*)>(.*?)</p>', html)

    saved, told = lines(a_form(draft=DRAFT))
    assert saved == ("Saved" if kept else "") and told[2] == webpages.KEPT.get(kept, "")
    assert told[1].endswith(" hidden") is (kept not in webpages.KEPT)
    assert lines(a_form())[0] == "" and lines(a_form())[1][2] == ""  # it is gone since
    assert lines(a_form(draft=DRAFT, unsaved=("no {x}", {"x": "<b>"})))[0] == "Not saved: no &lt;b&gt;"


def test_the_drafts_are_above_the_sessions():
    rows = [{"id": DRAFT, "text": "\n  Fix   the\nrest"}, {"id": "draft-1", "text": ""}]
    html = webpages.render_group(a_group(session(), drafts=rows, name="al pha"), "en")
    page = Page(html)
    links = page.all("a", "href")
    assert f"/p/al%20pha?draft={DRAFT}" in links and f"/drafts/{DRAFT}/delete?project=al%20pha" in links
    assert html.index(DRAFT) < html.index(ID)
    names = re.findall(r'<span class="name">(.*?)</span>', html)
    assert names[:2] == ["Fix the", "Draft"] and page.text.count("Draft") >= 3
    html = webpages.render_group(a_group(kind="chats", name="", drafts=rows), "en")
    assert f"/drafts/{DRAFT}/delete?chats=1" in Page(html).all("a", "href")
    assert "Drafts" not in Page(webpages.render_group(a_group(), "en")).text


def test_a_draft_is_deleted_on_a_page_that_quotes_it():
    html = webpages.render_delete_draft(deleting(text="Fix it\nand that"), "en")
    page = Page(html)
    assert "<blockquote>Fix it</blockquote>" in html and "changed" not in page.text
    assert page.all("form", "action") == [f"/drafts/{DRAFT}/delete"] and page.all("a", "href") == ["/p/alpha"]
    assert '<input type="hidden" name="base" value="b1">' in html and 'name="project" value="alpha"' in html
    again = webpages.render_delete_draft(deleting(changed=True), "en")
    assert "This draft changed since you opened it." in again


def test_the_script():
    script = webpages.NEW_SESSION_JS
    assert script.isascii()
    for word in ("eval", "innerHTML", "insertAdjacent", "outerHTML", "document.write", "XMLHttpRequest",
                 "localStorage", "sessionStorage", "Function(", "import", "http", "cookie"):  # fmt: skip
        assert word not in script, word
    # All that it asks of the service is to keep a draft.
    assert re.findall(r"fetch\((.{14})", script) == ['"/drafts/save"']
    # A browser refuses `keepalive` for more than 64 KiB, and the save with it.
    assert "keepalive: hiding && new Blob([body]).size <= KEEPALIVE_MAX" in script
    assert int(re.search(r"KEEPALIVE_MAX = (\d+);", script)[1]) == 60000
    # An overtaken save says "Saved" for itself alone: a later one may still fail.
    assert "if (last && !dirty()) say(answer.draft ? line.dataset.saved : \"\");" in script
    assert "kept(answer, mine === seq)" in script
    # A redirect is to the pairing page, which a followed one would hide.
    assert 'redirect: "manual"' in script and 'credentials: "same-origin"' in script
    # It says nothing of its own: a string in it is a name.
    code = re.sub(r"//.*", "", script)
    strings = set(re.findall(r'"([^"]*)"', code)) - {"use strict", " "}
    names = {"/drafts/save", "same-origin", "Content-Type", "application/json", "X-Collins-CSRF"}
    names |= {"worktree_touched", "sandbox_touched"}
    assert all(re.fullmatch(r"\{?[a-zA-Z0-9]*\}?", text) for text in strings - names), strings - names
    # A sentence has a space, or a capital: these are methods, states and events.
    assert {text for text in strings - names if re.search(r"^[A-Z]", text)} == {"POST", "DOMContentLoaded"}
    assert set(re.findall(r"`([^`]*)`", code)) == {"?draft=${encodeURIComponent(answer.draft)}"}
    # And what it names is there.
    html = webpages.render_group(a_group(), "en")
    assert all(f'id="{name}"' in html for name in re.findall(r'getElementById\("(\w+)"\)', script))
    for name in ("default-label", "plain-label", "none-label", "label", "efforts", "default-effort"):
        dashed = re.sub(r"-(\w)", lambda found: found[1].upper(), name)
        assert f"dataset.{dashed}" in script or f"facts.{dashed}" in script, name
        assert f"data-{name}=" in html, name
    for name in ("saving", "saved", "failed", "offline", "refused", "unpaired"):
        assert f"line.dataset.{name}" in script and f" data-{name}=" in html, name
    assert "told.dataset[answer.copied]" in script
    assert all(f"data-{why}=" in html for why in ("changed", "gone", "moved"))
    fields = set(re.findall(r"\bfield\.(\w+)", script))
    chat = webpages.render_group(a_group(kind="chats", name=""), "en")
    assert fields and all(f'name="{name}"' in html + chat for name in fields), fields


def test_an_overtaken_save_moves_neither_the_draft_nor_its_base():
    """A `stale` answer is about a save that a later one has already passed: the
    form keeps the draft and the base that one gave it, or gives it yet."""
    script = webpages.NEW_SESSION_JS
    _before, _start, kept = script.partition("const kept = (answer, last) => {\n")
    stale, returned, after = kept.partition("      return;\n    }\n")
    head, _open, body = stale.partition("    if (answer.stale) {\n")
    assert returned and body and "return" not in head
    code = re.sub(r"//.*", "", body).split()
    assert " ".join(code) == 'if (last && !dirty()) say(answer.draft ? line.dataset.saved : "");'
    # The only places that move either are after it.
    moves = re.findall(r"field\.(?:draft|base)\.value\s*=[^=]", script)
    assert len(moves) == 2 and after.count("field.draft.value = ") == after.count("field.base.value = ") == 1


# -- a launch (§3.8) ----------------------------------------------------------------------------


def shown(state, lang="en", **kw):
    html = webpages.render_launch(launched(state, **kw), lang)
    page = Page(html)
    refresh = [attrs["content"] for tag, attrs in page.tags if attrs.get("http-equiv") == "refresh"]
    assert page.all("a", "href")[0] == "/p/alpha" and page.all("form", "action") == []
    return page.text, refresh, page.all("a", "href")[1:]


def test_a_launch_on_its_way():
    for state, text in (
        ("queued", "Starting…"),
        ("starting", "Starting…"),
        ("running", "Started. Waiting for Remote Control…"),
    ):
        said, refresh, links = shown(state, session=ID)
        assert text in said and refresh == ["2"] and links == []


def test_a_launch_that_takes_a_minute():
    said, refresh, links = shown("starting", slow=True)
    assert "Claude Code may be waiting for an answer in its terminal" in said and refresh == links == []
    assert "Starting…" in shown("queued", slow=True)[0] and shown("queued", slow=True)[1] == ["2"]
    said, refresh, links = shown("running", slow=True, session=ID)
    assert "Started, but no Remote Control link yet" in said and refresh == [] and links == [f"/s/{ID}"]
    assert shown("running", slow=True)[2] == []


@pytest.mark.parametrize(
    "word, line",
    [
        ("on", None),
        ("unset", "Remote Control may not be on for this session."),
        ("off", "Remote Control isn't on at startup"),
        ("off-managed", "switched off by this machine's managed settings"),
    ],
)
def test_no_link_and_what_the_settings_say_of_it(word, line):
    said, _refresh, _links = shown("running", slow=True, remote_control=word)
    assert (line in said) if line else "startup" not in said
    assert "startup" not in shown("running", remote_control=word)[0]


def test_a_launch_with_its_link():
    said, refresh, links = shown("link", link=LINK, session=ID, slow=True)
    assert "Open in Claude" in said and refresh == [] and links == [LINK, f"/s/{ID}"]


def test_a_launch_that_failed():
    said, refresh, links = shown("failed", text=("no {what}", {"what": "pty"}), kept=True, session=ID)
    assert "no pty" in said and "Your prompt is kept as a draft" in said
    assert refresh == [] and links == [f"/s/{ID}"]
    assert "draft" not in shown("failed", text=("no", {}))[0]


def test_a_prompt_that_is_nowhere_else_is_there_to_copy():
    html = webpages.render_launch(
        launched("failed", text=("no", {}), kept=False, prompt="\n<b> & more"), "en"
    )
    assert 'rows="8" readonly>\n\n&lt;b&gt; &amp; more</textarea>' in html
    assert "could not be saved as a draft. Copy it from here:" in Page(html).text
    # Nobody copies off a page that loads itself again.
    said, refresh, _links = shown("running", kept=False, prompt="my words")
    assert "my words" in said and refresh == []


def test_a_resume_speaks_of_no_prompt():
    assert "draft" in shown("starting", slow=True)[0]
    said, refresh, _links = shown("starting", slow=True, resumed=True)
    assert "waiting for an answer in its terminal" in said and "draft" not in said and refresh == []


def test_a_chat_leads_back_to_the_chats():
    page = Page(webpages.render_launch(launched("queued", name="", kind="chats"), "en"))
    assert page.all("a", "href") == ["/chats"] and "New chat" in page.text
    assert "Resume session" in shown("running", resumed=True)[0]


def test_adding_a_project():
    assert "/projects/new" in Page(webpages.render_home(home(), "en")).all("a", "href")
    html = webpages.render_add_project(adding(path="~/x", trust=True, notice=("no", {})), "en")
    assert 'value="~/x"' in html and " checked>" in html and '<p class="notice">no</p>' in html
    assert " checked>" not in webpages.render_add_project(adding(), "en")


def test_who_paired_by_a_qr_code_finds_the_certificate_from_the_projects():
    assert "/cert" in Page(webpages.render_home(home(), "en")).all("a", "href")
    assert "/" in Page(webpages.render_cert({"fingerprint": "AB"}, "en")).all("a", "href")


def test_a_home_screen_shortcut_is_called_collins():
    html = webpages.render_home(home(), "en")
    assert "<title>Collins</title>" in html and "<h1>Collins Projects</h1>" in html
    group = webpages.render_group(a_group(), "en")
    assert "<title>alpha · Collins</title>" in group
    assert '<meta name="apple-mobile-web-app-title" content="Collins">' in group  # an iPhone's
