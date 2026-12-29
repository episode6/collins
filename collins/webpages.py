# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The web interface's pages (`~/specs/collins/mobile-web.md` §3.6): each a
function from a plain dict and a language to the text of a page.

Everything put into a page goes through `_h` (escaped, quotes too) or is markup
written here, and the response headers (`service/web.py`) allow no inline style
and no inline script: what a page looks like is `CSS`, served as one file, and
there are two scripts: `NEW_SESSION_JS`, for the New session form (its effort list, and
saving it as a draft while it is written), and `OPENED_JS`, which says that a link
to Claude was followed. Neither
has text of its own (each is in an attribute the page has, translated), and
the page works without them. The strings are the app's own catalogue's, in the
language the browser asks for (`language_for`).

GTK-free, and no `gi` at all.
"""

from __future__ import annotations

import html
import json
import re
from urllib.parse import quote

from . import i18n
from .claudemodels import EFFORT_LABELS, EFFORT_LEVELS
from .i18n import N_
from .newchat import draft_label
from .remotelink import RC_OFF, RC_OFF_MANAGED, RC_UNSET
from .webauth import DEVICE_NAME_MAX
from .webprmarks import OCTICONS

ICON_PATH = "/static/icon-192.png"
ICON_512_PATH = "/static/icon-512.png"
MASKABLE_ICON_PATH = "/static/icon-maskable-512.png"
TOUCH_ICON_PATH = "/static/apple-touch-icon.png"
MANIFEST_PATH = "/static/app.webmanifest"

# What makes a page on a home screen an app of its own, with no browser around it.
# From whichever page it was added, it opens on the projects.
MANIFEST = json.dumps(
    {
        "id": "/",
        "name": "Collins",
        "short_name": "Collins",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#262320",
        "icons": [
            {"src": ICON_PATH, "sizes": "192x192", "type": "image/png"},
            {"src": ICON_512_PATH, "sizes": "512x512", "type": "image/png"},
            {"src": MASKABLE_ICON_PATH, "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
)

CSS = """\
:root {
  color-scheme: light dark;
  --bg: #fafafa; --fg: #1d1d20; --dim: #5e5c64; --card: #ffffff;
  --line: #deddda; --accent: #1c71d8; --on-accent: #ffffff;
  --working: #1c71d8; --unread: #26803b; --waiting: #b35c00;
  --interrupted: #c01c28;
  --pr-merged: #8250df; --pr-green: #1a7f37; --pr-red: #cf222e;
  --pr-yellow: #bf8700; --pr-grey: #59636e;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #1d1d20; --fg: #f6f5f4; --dim: #c0bfbc; --card: #2e2e32;
    --line: #46464b; --accent: #78aeed; --on-accent: #1d1d20;
    --working: #78aeed; --unread: #8ff0a4; --waiting: #ffbe6f;
    --interrupted: #ff938c;
    --pr-merged: #a371f7; --pr-green: #3fb950; --pr-red: #f85149;
    --pr-yellow: #d29922; --pr-grey: #9198a1;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--fg);
  font: 1rem/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
}
main { max-width: 40rem; margin: 0 auto; padding: 1rem; overflow-wrap: anywhere; }
h1 { font-size: 1.5rem; line-height: 1.25; margin: 0.5rem 0 1rem; }
h2 { font-size: 1.125rem; margin: 1.5rem 0 0.5rem; }
a { color: var(--accent); }
li { margin: 0.25rem 0; }
.dim { color: var(--dim); }
.row {
  display: flex; align-items: center; justify-content: center;
  min-height: 56px; margin: 0.5rem 0; padding: 0.5rem 1rem; border-radius: 12px;
  background: var(--accent); color: var(--on-accent);
  font-weight: 600; text-align: center; text-decoration: none;
}
button.row { width: 100%; border: 0; font-family: inherit; font-size: 1rem; }
.row.quiet { background: var(--card); color: var(--fg); border: 1px solid var(--line); }
label { display: block; margin: 1rem 0 0.25rem; font-weight: 600; }
input[type="text"], textarea, select {
  display: block; width: 100%; min-height: 56px; padding: 0.5rem 1rem;
  border: 1px solid var(--line); border-radius: 12px;
  background: var(--card); color: var(--fg); font: inherit;
}
textarea { min-height: 7rem; resize: vertical; }
select:disabled { color: var(--dim); }
label.box { display: flex; align-items: center; gap: 0.75rem; min-height: 44px; margin: 0.5rem 0 0; }
label.box { font-weight: 400; }
label.box input { flex: none; width: 1.5rem; height: 1.5rem; margin: 0; accent-color: var(--accent); }
.pickers { display: flex; flex-wrap: wrap; column-gap: 0.75rem; margin-bottom: 0.5rem; }
.pickers > div { flex: 1 1 14rem; min-width: 0; }
.notice {
  padding: 0.75rem 1rem; border: 1px solid var(--line); border-radius: 12px;
  background: var(--card);
}
nav a { display: inline-block; padding: 0.75rem 0; }
.list { list-style: none; margin: 1rem 0; padding: 0; }
.item {
  display: flex; align-items: center; gap: 0.5rem; min-height: 56px; margin: 0.5rem 0;
  padding-right: 0.5rem; border: 1px solid var(--line); background: var(--card);
  border-left-width: 4px; border-radius: 0 12px 12px 0;
}
/* A session that does not run: the sidebar's flat row and dimmed text (app.py's
   :not(.running) rules). The border stays, unseen, so that its text lines up,
   and the colors below, which come after it, still show on its left. */
.item.ended { border-color: transparent; background: none; }
.item.ended .name, .item.ended .facts > :not(.chip) { color: var(--fg); opacity: 0.55; }
/* The bar down the left edge is the sidebar's guide line, in its colors: the card's
   own gray, or what a run left behind. */
.item.unseen { border-left-color: #2ec27e; }
.item.interrupted { border-left-color: #e01b24; }
/* Work going on in it: the sidebar's barber pole (app.py has the same blues, slant,
   period and pace), painted over that bar so that no text moves. The
   tile's 12px are one step up a 135deg slant of 8.485px, which is what makes it
   meet itself. */
.item.busy {
  border-left-color: transparent;
  background-image: repeating-linear-gradient(135deg,
    #1c71d8 0px, #1c71d8 4.243px, #99c1f1 4.243px, #99c1f1 8.485px);
  background-origin: border-box; background-clip: border-box;
  background-repeat: repeat-y; background-size: 4px 12px; background-position: 0 0;
  animation: barber-pole 900ms linear infinite;
}
@keyframes barber-pole {
  from { background-position: 0 12px; }
  to { background-position: 0 0; }
}
@media (prefers-reduced-motion: reduce) {
  .item.busy { animation: none; }
}
.open.pic { display: flex; align-items: center; gap: 0.75rem; }
.open.pic > span { flex: 1; min-width: 0; }
.icon { flex: none; width: 1.75rem; height: 1.75rem; fill: var(--dim); object-fit: contain; }
h1 .icon { margin-right: 0.6rem; vertical-align: -0.3rem; }
.open { flex: 1; min-width: 0; padding: 0.5rem 0 0.5rem 0.8rem; color: inherit; text-decoration: none; }
.name {
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden;
  font-weight: 600; line-height: 1.3;
}
/* A pull request's mark, beside a session's title (which alone is dimmed when it
   does not run) or in the list on its page. */
.titled { display: flex; gap: 0.4rem; }
.pr-mark { flex: none; width: 1.25rem; height: 1.25rem; }
.pr-merged { fill: var(--pr-merged); }
.pr-green { fill: var(--pr-green); }
.pr-red { fill: var(--pr-red); }
.pr-yellow { fill: var(--pr-yellow); }
.pr-grey { fill: var(--pr-grey); }
.facts { display: flex; flex-wrap: wrap; gap: 0 0.75rem; font-size: 0.875rem; color: var(--dim); }
.chip { white-space: nowrap; }
.chip svg { width: 0.5rem; height: 0.5rem; margin-right: 0.35rem; fill: currentColor; }
.working { color: var(--working); }
.unread { color: var(--unread); }
.waiting { color: var(--waiting); }
.chip.interrupted { color: var(--interrupted); }
.item .row { flex: none; width: auto; min-height: 44px; margin: 0; padding: 0.25rem 0.75rem; }
.item .row { font-size: 0.875rem; border-radius: 8px; }
#saved { min-height: 1.5rem; margin: 0.5rem 0 0; text-align: center; }
.pages { display: flex; justify-content: space-between; align-items: center; gap: 0.5rem; }
blockquote {
  margin: 0.5rem 0 1rem; padding: 0.75rem 1rem; border-left: 4px solid var(--line);
  background: var(--card); white-space: pre-wrap;
}
.fingerprint {
  display: block; padding: 0.75rem 1rem; border: 1px solid var(--line); border-radius: 12px;
  background: var(--card); font-family: ui-monospace, monospace; font-size: 0.875rem;
}
"""


# Each model of the form says what its effort list may have: `data-efforts` (none:
# every level) and `data-default-effort`. The form says where it is (`data-here`),
# and `#saved` and `#told` what is to be said of a save. What the server answers one
# is `webdrafts.Saved.reply`'s. Served as a file; ES2017.
NEW_SESSION_JS = """\
"use strict";
// What the New session form does by itself: its effort list follows its model, and
// what is in it is kept as a draft. The page works without any of it, and the
// server checks all of it again. Every text here is one the page has.

// Only the levels the model takes, the default it runs at, and a pick it does not
// take let go, as in Collins' own window.
const followModel = () => {
  const model = document.getElementById("model");
  const effort = document.getElementById("effort");
  if (!model || !effort) return;
  const levels = Array.from(effort.options).filter((option) => option.value);
  const unpicked = Array.from(effort.options).find((option) => !option.value);
  const follow = () => {
    const facts = model.options[model.selectedIndex].dataset;
    const takes = facts.efforts === undefined ? null : facts.efforts.split(" ").filter(Boolean);
    for (const option of levels) {
      const taken = !takes || takes.includes(option.value);
      option.hidden = option.disabled = !taken;
      option.textContent = option.dataset.label;
      if (!taken && option.selected) effort.value = "";
    }
    const own = levels.find((option) => option.value === facts.defaultEffort);
    const none = Boolean(takes) && !takes.length;
    effort.disabled = none;
    if (none) unpicked.textContent = effort.dataset.noneLabel;
    else if (!own) unpicked.textContent = effort.dataset.plainLabel;
    else unpicked.textContent = effort.dataset.defaultLabel.replace("{level}", () => own.dataset.label);
  };
  model.addEventListener("change", follow);
  // A browser may put its own memory of a form back after the page is ready.
  window.addEventListener("pageshow", follow);
  follow();
};

// The form is saved a second after the last change, and at once as the page is
// hidden. The server decides where the text goes and says which draft that is:
// nothing is lost by a save that crosses another, and nothing is kept here.
const keepDraft = () => {
  const form = document.getElementById("new");
  const line = document.getElementById("saved");
  const told = document.getElementById("told");
  if (!form || !line || !told) return;
  const field = form.elements;
  const DEBOUNCE = 1000;
  const AGAIN = 5000;
  const TIMEOUT = 10000;
  const KEEPALIVE_MAX = 60000; // bytes; a browser refuses a longer one outright

  const choice = (box, touched) => (field[box] && field[touched].value ? field[box].checked : null);
  const content = () => ({
    text: field.prompt.value,
    model: field.model.value,
    effort: field.effort.value,
    worktree: choice("worktree", "worktree_touched"),
    sandbox: choice("sandboxed", "sandbox_touched"),
  });
  let sent = JSON.stringify(content()); // the content of the last save, or of the draft as it came
  let seq = 0; // the last save sent
  let heard = 0; // the last one answered: an answer to an earlier one is no news
  let saving = null; // the ordinary save on its way, of which there is one at most
  let waiting = false; // a save was due meanwhile
  let leaving = false; // the last save was sent as the page was hidden
  let failed = "unsaved" in form.dataset;
  let unheard = false; // with no answer: a Start would meet none either
  let unpaired = false; // the server does not know this browser any more
  let retried = false;
  let starting = false;
  let due = 0;
  let again = 0;
  const flights = new Set();
  const dirty = () => JSON.stringify(content()) !== sent;

  const say = (text) => {
    line.textContent = text;
  };
  const sorry = (reason) => say(line.dataset.failed.replace("{reason}", () => reason));

  const kept = (answer, last) => {
    failed = unheard = unpaired = retried = false;
    if (answer.stale) {
      // A save this late or a later one is kept: what is in the form, if there is
      // no later one. Else that one's own answer, or the lack of it, says.
      if (last && !dirty()) say(answer.draft ? line.dataset.saved : "");
      return;
    }
    if (answer.draft || field.draft.value) {
      const at = answer.draft ? `?draft=${encodeURIComponent(answer.draft)}` : "";
      window.history.replaceState(null, "", form.dataset.here + at);
    }
    field.draft.value = answer.draft;
    field.base.value = answer.base || "";
    if (answer.copied) {
      told.textContent = told.dataset[answer.copied];
      told.hidden = false;
    }
    if (!dirty()) say(answer.draft ? line.dataset.saved : "");
  };

  const lost = (reply, answer) => {
    failed = true;
    unpaired = Boolean(reply) && (reply.type === "opaqueredirect" || reply.status === 403);
    const answered = Boolean(reply) && !unpaired && reply.status !== 200;
    unheard = !answered;
    if (unpaired) sorry(line.dataset.unpaired);
    else if (answered) sorry(answer.error || line.dataset.refused);
    else sorry(line.dataset.offline);
    const passes = !unpaired && (!answered || reply.status === 429);
    if (passes && !retried) {
      again = setTimeout(() => {
        retried = true;
        save();
      }, AGAIN);
    }
  };

  const send = async (hiding) => {
    clearTimeout(due);
    clearTimeout(again);
    const mine = ++seq;
    const now = content();
    sent = JSON.stringify(now);
    leaving = hiding;
    const where = field.chats ? { chats: true } : { project: field.project.value };
    const page = { draft: field.draft.value, base: field.base.value, page: field.once.value, seq: mine };
    const body = JSON.stringify({ ...where, ...page, ...now });
    const late = new AbortController();
    const timer = setTimeout(() => late.abort(), TIMEOUT);
    if (!hiding) say(line.dataset.saving);
    let reply = null;
    let answer = {};
    try {
      reply = await fetch("/drafts/save", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Collins-CSRF": field.csrf.value },
        body,
        credentials: "same-origin",
        redirect: "manual",
        keepalive: hiding && new Blob([body]).size <= KEEPALIVE_MAX,
        signal: late.signal,
      });
      answer = await reply.json();
    } catch (_) {
      if (reply && reply.status === 200) reply = null; // cut off: nobody knows
    }
    clearTimeout(timer);
    if (mine < heard) return;
    heard = mine;
    if (reply && reply.status === 200) kept(answer, mine === seq);
    else lost(reply, answer);
  };

  const track = (flight) => {
    flights.add(flight);
    return flight.finally(() => flights.delete(flight));
  };

  const save = () => {
    if (saving) {
      waiting = true;
      return saving;
    }
    waiting = false;
    saving = track(send(false)).then(() => {
      saving = null;
      if (waiting && dirty()) save();
    });
    return saving;
  };
  const settled = async () => {
    while (saving || flights.size) await (saving || Promise.all(flights));
  };
  const saveIfNeeded = () => {
    if (dirty() || (failed && !unpaired)) save();
  };

  const changed = (event) => {
    if (event.target === field.worktree) field.worktree_touched.value = "1";
    if (event.target === field.sandboxed) field.sandbox_touched.value = "1";
    retried = false;
    clearTimeout(again);
    clearTimeout(due);
    due = setTimeout(saveIfNeeded, DEBOUNCE);
  };
  form.addEventListener("input", changed);
  form.addEventListener("change", changed);

  // Beside a save on its way, too: that one may end with the page. Not beside a
  // Start, which has the text.
  const hide = () => {
    const unkept = flights.size || (failed && !unpaired);
    if (dirty() || (unkept && !leaving && !starting)) track(send(true));
  };
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") hide();
    else saveIfNeeded();
  });
  window.addEventListener("pagehide", hide);
  window.addEventListener("pageshow", () => {
    starting = false;
  });
  window.addEventListener("online", saveIfNeeded);

  // Start goes with a form whose draft is known to be there. It does not go where
  // the page would be lost to a failure, and the text with it.
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (starting) return;
    starting = true;
    clearTimeout(due);
    clearTimeout(again);
    waiting = false;
    await settled();
    if (dirty() || failed) {
      save();
      await settled();
    }
    clearTimeout(again);
    if (failed && unheard) starting = false;
    else form.submit();
  });
};

document.addEventListener("DOMContentLoaded", () => {
  followModel();
  keepDraft();
});
"""

OPENED_JS = """\
"use strict";
// A link to Claude leaves these pages, so the server is told that the session was
// opened: it is read then, as in Collins' own window. The link never waits for it.
const opened = async (link) => {
  try {
    const reply = await fetch(link.dataset.opened, {
      method: "POST",
      body: new URLSearchParams({ csrf: link.dataset.csrf }),
      credentials: "same-origin",
      redirect: "manual",
      keepalive: true, // the page may be gone before it is sent
    });
    if (!reply.ok) return;
  } catch (_) {
    return; // it stays unread, here as there
  }
  const place = link.closest(".item") || document;
  if (place !== document) place.classList.remove("unseen");
  for (const chip of place.querySelectorAll(".chip.unread")) chip.remove();
};
const follow = (event) => {
  if (event.type === "auxclick" && event.button !== 1) return; // the middle one opens it too
  const link = event.target.closest("a[data-opened]");
  if (link) opened(link);
};
document.addEventListener("click", follow);
document.addEventListener("auxclick", follow);
"""
OPENED_SCRIPT = '<script src="/static/opened.js" defer></script>\n'


def language_for(accept: str | None) -> str:
    """The first language of an `Accept-Language` header that the app has, as
    its code; English for none. In the header's own order, since a browser
    writes its first choice first; `q=0` is a language that is not wanted."""
    codes = {code for code, _name in i18n.LANGUAGES if code}
    for tag in (accept or "")[:200].split(","):
        if re.search(r";\s*q=0(\.0*)?\s*$", tag, re.IGNORECASE):
            continue
        match = re.match(r"\s*([A-Za-z]{2,3})(?![A-Za-z])", tag)
        if match and match[1].lower() in codes:
            return match[1].lower()
    return "en"


def _h(text: object) -> str:
    """Escaped, and fit for UTF-8: half a surrogate pair, which a transcript's
    JSON can hold, is a question mark and not a page that cannot be sent."""
    return html.escape(str(text).encode("utf-8", "replace").decode("utf-8"), quote=True)


def _t(lang: str, msgid: str, **args: object) -> str:
    """The string in *lang*, escaped whole, its args included."""
    return _h(i18n.translate(msgid, args or None, lang))


def said(lang: str, notice: tuple[str, dict]) -> str:
    """A msgid and its args, which may name an effort level, in *lang*: plain
    text, not a page's."""
    msgid, args = notice
    args = dict(args)
    if args.get("level") in EFFORT_LABELS:
        args["level"] = i18n.translate(EFFORT_LABELS[args["level"]], None, lang)
    return i18n.translate(msgid, args or None, lang)


def _page(lang: str, title: str, body: str) -> str:
    """A whole page. *title* is a msgid, *body* markup."""
    return _page_named(lang, _t(lang, title), body)


def _page_named(
    lang: str, heading: str, body: str, back: str = "", head: str = "", title: str = ""
) -> str:
    """A whole page with a heading that is markup already, as *body* is, the
    way back (`_back`) over it, *head* for what else its head has, and *title*
    (markup) where that is not the heading's: a phone's home screen names its
    shortcut by it, and takes the icons."""
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{_h(lang)}">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{title or f'{heading} · Collins'}</title>\n"
        '<meta name="apple-mobile-web-app-title" content="Collins">\n'
        f'<link rel="manifest" href="{MANIFEST_PATH}">\n'
        f'<link rel="icon" type="image/png" sizes="192x192" href="{ICON_PATH}">\n'
        f'<link rel="apple-touch-icon" sizes="180x180" href="{TOUCH_ICON_PATH}">\n'
        f'<link rel="stylesheet" href="/static/app.css">\n{head}'
        f"</head>\n<body>\n<main>\n{back}<h1>{heading}</h1>\n{body}\n</main>\n</body>\n</html>\n"
    )


def _paragraph(lang: str, msgid: str, **args: object) -> str:
    return f"<p>{_t(lang, msgid, **args)}</p>"


def _steps(lang: str, *msgids: str) -> str:
    return "<ol>\n" + "\n".join(f"<li>{_t(lang, msgid)}</li>" for msgid in msgids) + "\n</ol>"


# -- the certificate -----------------------------------------------------------------


def render_cert(model: dict, lang: str) -> str:
    """How a phone comes to trust the certificate. *model*: its `fingerprint`
    as an install screen shows it."""
    parts = [
        _paragraph(
            lang,
            N_(
                "Your phone warns about this site until it trusts the certificate below. Collins made it on "
                "the machine you are connected to, signed this site's own certificate with it, and kept no "
                "key that could sign another."
            ),
        ),
        f"<h2>{_t(lang, N_('Fingerprint (SHA-256)'))}</h2>",
        f'<code class="fingerprint">{_h(model["fingerprint"])}</code>',
        _paragraph(
            lang,
            N_(
                "Compare it with the one your phone shows when it installs the certificate, and with the one "
                "in Collins' Preferences, under Web interface, or that “collins-service --web-pair” prints "
                "on the computer Collins runs on. If they differ, do not install it."
            ),
        ),
        "<h2>Android</h2>",
        f'<a class="row" href="/collins.crt">{_t(lang, N_("Download the certificate"))}</a>',
        _steps(
            lang,
            N_("Open Settings and search for “CA certificate”."),
            N_("Choose Install anyway, then the file you downloaded (collins.crt)."),
            N_("Close this page and open it again. The warning is gone."),
        ),
        _paragraph(
            lang,
            N_(
                "Chrome can go on marking the site as not secure after you went past its warning. A new "
                "incognito tab shows whether the certificate is trusted."
            ),
        ),
        "<h2>iPhone</h2>",
        f'<a class="row" href="/collins.mobileconfig">{_t(lang, N_("Download the profile"))}</a>',
        _steps(
            lang,
            N_("Open Settings, then Profile Downloaded, and install it."),
            N_("Open General, About, Certificate Trust Settings and switch Collins on."),
            N_("Delete any older Collins profile under General, VPN & Device Management."),
        ),
        f'<p class="dim">{_t(lang, N_("Not tested on an iPhone yet."))}</p>',
        f"<h2>{_t(lang, N_('After a change'))}</h2>",
        _paragraph(
            lang,
            N_(
                "A new address, another list of names or a renewal makes a new certificate, and every phone "
                "has to trust it again. Remove the old one then: it is of no more use."
            ),
        ),
    ]
    heading = _t(lang, N_("Trust this certificate"))
    return _page_named(lang, heading, "\n".join(parts), back=_back("/", _t(lang, N_("Projects"))))


# -- pairing ---------------------------------------------------------------------------

# What the page says over its form, by the model's `notice`.
PAIR_NOTICES = {
    "wrong": N_("That code is wrong, was used already or has run out. Get a new one and try again."),
    "paused": N_("Pairing is paused for a few minutes: too many wrong codes were tried."),
    "full": N_(
        "As many phones are paired as Collins allows. Revoke one in Collins' Preferences, under Web "
        "interface, or with “collins-service --web-unpair”, then get a new code."
    ),
    "unsaved": N_(
        "Collins could not save this phone, so it is not paired. Its log says why. Get a new code to try "
        "again."
    ),
}


def render_pair(model: dict, lang: str) -> str:
    """The form that pairs a phone. *model*: the `code` out of the address, ""
    for one to be typed, and a `notice` (`PAIR_NOTICES`), "" for none."""
    parts = []
    if model["notice"]:
        parts.append(f'<p class="notice">{_t(lang, PAIR_NOTICES[model["notice"]])}</p>')
    parts.append('<form method="post" action="/pair" autocomplete="off">')
    if model["code"]:
        parts.append(f'<input type="hidden" name="code" value="{_h(model["code"])}">')
    else:
        parts += [
            _paragraph(
                lang,
                N_(
                    "Choose “Pair a phone” in Collins' Preferences, under Web interface, or run "
                    "“collins-service --web-pair” on the computer Collins runs on. It shows a code that is "
                    "good for ten minutes, once."
                ),
            ),
            f'<label for="code">{_t(lang, N_("Pairing code"))}</label>',
            '<input type="text" id="code" name="code" maxlength="32" autocapitalize="characters" '
            'autocorrect="off" spellcheck="false" required>',
        ]
    parts += [
        f'<label for="name">{_t(lang, N_("Device name"))}</label>',
        f'<input type="text" id="name" name="name" maxlength="{DEVICE_NAME_MAX}">',
        f'<p class="dim">{_t(lang, N_("What Collins lists this phone as."))}</p>',
        f'<button class="row">{_t(lang, N_("Pair"))}</button>',
        "</form>",
        f'<p><a href="/cert">{_t(lang, N_("Trust this certificate"))}</a></p>',
    ]
    return _page(lang, N_("Pair this phone"), "\n".join(parts))


# -- projects and sessions -------------------------------------------------------------

# The groups of the list that are no project, by `kind`: their address and name.
# A project is `/p/<its name>`, so none can be taken for them.
SPECIAL_GROUPS = {"fav": ("/favorites", N_("Favorites")), "chats": ("/chats", N_("Chats"))}


def group_path(kind: str, name: str) -> str:
    """The address of a group's page."""
    if kind in SPECIAL_GROUPS:
        return SPECIAL_GROUPS[kind][0]
    return "/p/" + quote(name, safe="", errors="surrogatepass")


def draft_path(group: tuple[str, str], draft: str, kept: str = "") -> str:
    """The address of a group's page with the draft in its form, "" for none.
    *kept* is what the page has to say of it (`KEPT`)."""
    here = group_path(*group)
    if not draft:
        return here
    said = f"&kept={quote(kept, safe='')}" if kept else ""
    return f"{here}?draft={quote(draft, safe='', errors='surrogatepass')}{said}"


def new_path(group: tuple[str, str]) -> str:
    """The address of a group's page with its form, whatever runs there."""
    return f"{group_path(*group)}?new=1"


def _group_name(lang: str, group: dict) -> str:
    """The name of a group, escaped."""
    special = SPECIAL_GROUPS.get(group["kind"])
    return _t(lang, special[1]) if special else _h(group["name"])


# What a group with no icon of its own has: the window's three, as paths.
GROUP_ICONS = {
    "fav": "M12 2.5l2.9 6.2 6.6.8-4.9 4.6 1.3 6.7L12 17.5l-5.9 3.3 1.3-6.7-4.9-4.6 6.6-.8z",
    "chats": "M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-8l-5 4v-4H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z",
    "proj": "M3 5a2 2 0 0 1 2-2h4.6l2 2.5H19a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
}


def icon_path(name: str, version: str) -> str:
    """The address of the icon of the project *name*, as it is at *version*."""
    return f"{group_path('proj', name)}/icon?v={quote(version, safe='', errors='surrogatepass')}"


def _group_icon(group: dict, lazy: bool = False) -> str:
    """The picture beside a group's name: a project's own icon (`icon`, its
    version, "" for none), else the one of its kind. It says nothing the name
    does not. *lazy* is for a list: each icon is a connection the first time,
    and a source is answered twenty a second, so those out of sight wait."""
    if group["kind"] == "proj" and group.get("icon"):
        src = _h(icon_path(group["name"], group["icon"]))
        wait = ' loading="lazy"' if lazy else ""
        return f'<img class="icon" src="{src}" alt="" width="28" height="28"{wait}>'
    path = GROUP_ICONS.get(group["kind"], GROUP_ICONS["proj"])
    return f'<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="{path}"/></svg>'


def _back(path: str, name: str) -> str:
    """The link back to *path*; *name* is markup."""
    return f'<nav><a href="{_h(path)}">‹ {name}</a></nav>\n'


def _hidden(name: str, value: str) -> str:
    return f'<input type="hidden" name="{name}" value="{_h(value)}">'


def _notice(lang: str, notice: tuple[str, dict]) -> str:
    """`said`, in a frame."""
    return f'<p class="notice">{_h(said(lang, notice))}</p>'


def _button(lang: str, action: str, label: str, csrf: str, quiet: bool = False) -> str:
    """A form of one button."""
    return (
        f'<form method="post" action="{_h(action)}">'
        f"{_hidden('csrf', csrf)}"
        f'<button class="row{" quiet" if quiet else ""}">{_t(lang, label)}</button></form>'
    )


def _chip(kind: str, text: str) -> str:
    """A dot and a word of state; *text* is markup."""
    dot = '<svg viewBox="0 0 8 8" aria-hidden="true"><circle cx="4" cy="4" r="4"/></svg>'
    return f'<span class="chip {kind}">{dot}{text}</span>'


def _facts(lang: str, session: dict) -> str:
    """When the session last did something, and its chips. None says that it is
    open: its row's card does, and its own page's link or Resume button."""
    parts = [f"<span>{_h(session['subtitle'])}</span>"]
    if session["busy"]:
        parts.append(_chip("working", _t(lang, N_("Working"))))
    elif session["interrupted"]:
        parts.append(_chip("interrupted", _t(lang, N_("Interrupted"))))
    if session["unread"]:
        parts.append(_chip("unread", _t(lang, N_("Unread"))))
    if session["waiting"]:
        parts.append(_chip("waiting", _t(lang, N_("Waiting"))))
    return "".join(parts)


# A pull request's mark is the window's (`prmenu`, which a test holds these to): what
# it is, and on the corner how it stands. Each a drawing of `OCTICONS` and its color.
PR_STATES = {
    "MERGED": ("git-merge", "pr-merged"),
    "OPEN": ("git-pull-request", "pr-green"),
    "DRAFT": ("git-pull-request-draft", "pr-grey"),
    "CLOSED": ("git-pull-request-closed", "pr-red"),
}
PR_STATE_UNKNOWN = ("git-pull-request", "pr-grey")
PR_BADGES = {
    "failed": ("x-circle-fill", "pr-red"),
    "conflict": ("x-circle-fill", "pr-red"),
    "pending": ("circle-fill", "pr-yellow"),
    "unresolved": ("alert-fill", "pr-yellow"),
    "passed": ("check-circle-fill", "pr-green"),
}


def _pr_mark(state: str | None, badge: str | None, label: str = "") -> str:
    """The mark, in a square of 20: the state's drawing is 16, in the top right
    corner with a badge of 10 in the bottom left one, or in the middle with none.
    *label* (markup) is what it says to who cannot see it; "" where the text beside
    it does."""

    def drawn(icon: tuple[str, str], x: int, y: int, side: int) -> str:
        size, path = OCTICONS[icon[0]]
        scale = "" if size == side else f" scale({side / size:.4g})"
        return f'<path class="{icon[1]}" transform="translate({x} {y}){scale}" d="{path}"/>'

    corner = PR_BADGES.get(badge or "")
    base = PR_STATES.get(state or "", PR_STATE_UNKNOWN)
    parts = drawn(base, 4, 0, 16) + drawn(corner, 0, 10, 10) if corner else drawn(base, 2, 2, 16)
    said = f'role="img" aria-label="{label}"' if label else 'aria-hidden="true"'
    return f'<svg class="pr-mark" viewBox="0 0 20 20" {said}>{parts}</svg>'


def _session_mark(lang: str, session: dict) -> str:
    """The one mark of a session's pull requests, "" with none."""
    if not session["prs"]:
        return ""
    each = [
        " ".join([pr["slug"], *(said(lang, one) for one in (*pr["standing"], *pr["checks"]))])
        for pr in session["prs"]
    ]
    return _pr_mark(session["pr_state"], session["pr_badge"], _h(", ".join(each)))


def _pull_requests(lang: str, prs: list[dict]) -> list[str]:
    """A session's pull requests, each a link to its page on GitHub."""
    if not prs:
        return []
    items = []
    for pr in prs:
        title = _h(pr["title"]) or _t(lang, N_("Pull request"))
        checks = ", ".join(said(lang, one) for one in pr["checks"])
        facts = [pr["slug"], *(said(lang, one) for one in pr["standing"]), *([checks] if checks else [])]
        spans = "".join(f"<span>{_h(fact)}</span>" for fact in facts)
        items.append(_item(pr["url"], title, spans, away=True, icon=_pr_mark(pr["state"], pr["badge"])))
    return [f"<h2>{_t(lang, N_('Pull requests'))}</h2>", _list(items)]


def _action(lang: str, session: dict, csrf: str) -> str:
    """What can be done with a session: its link, or Resume, or nothing."""
    if session["link"]:
        return (
            f'<a class="row" href="{_h(session["link"])}"{AWAY}{_tells(session["id"], csrf)}>'
            f"{_t(lang, N_('Open in Claude'))}</a>"
        )
    if session["resumable"]:
        return _button(lang, f"/s/{quote(session['id'], safe='')}/resume", N_("Resume"), csrf, quiet=True)
    return ""


# A page that is not ours, which opens beside it.
AWAY = ' target="_blank" rel="noopener noreferrer"'


def _tells(session_id: str, csrf: str) -> str:
    """What a link to Claude has for `OPENED_JS`; "" for a session with no page yet."""
    if not session_id:
        return ""
    return f' data-opened="/s/{quote(session_id, safe="")}/opened" data-csrf="{_h(csrf)}"'


def _item(
    href: str,
    name: str,
    facts: str,
    action: str = "",
    away: bool = False,
    icon: str = "",
    look: str = "",
    mark: str = "",
    tells: str = "",
) -> str:
    """A row of a list; all of it is markup but *href*. *tells* is `_tells`' for its
    link, *icon* the picture before its text, *mark* the one beside its name, and
    *look* how its card is drawn (`_look`)."""
    name = f'<span class="name">{name}</span>'
    if mark:
        name = f'<span class="titled">{mark}{name}</span>'
    row = f'<li class="item{f" {look}" if look else ""}">'
    text = f'{name}<span class="facts">{facts}</span>'
    if icon:
        opened = f'<a class="open pic" href="{_h(href)}"{AWAY if away else ""}{tells}>'
        return f'{row}{opened}{icon}<span>{text}</span></a>{action}</li>'
    opened = f'<a class="open" href="{_h(href)}"{AWAY if away else ""}{tells}>'
    return f"{row}{opened}{text}</a>{action}</li>"


def _list(items: list[str]) -> str:
    return '<ul class="list">\n' + "\n".join(items) + "\n</ul>"


def _look(session: dict) -> str:
    """How a session's row is drawn, by the sidebar's order of what counts most:
    "busy" has the barber pole, "interrupted" and "unseen" color the bar, and
    "" leaves it gray. "ended", for one that does not run, is flat and dimmed:
    it has no gray bar and no pole, and keeps the other two."""
    if session["running"] and session["busy"]:
        return "busy"
    bar = "interrupted" if session["interrupted"] else "unseen" if session["unread"] else ""
    return bar if session["running"] else f"ended {bar}".rstrip()


def _sessions(lang: str, sessions: list[dict], csrf: str) -> str:
    """Rows of sessions. One with a link opens in Claude, and its own page is
    behind a button; any other opens its own page."""
    items = []
    for session in sessions:
        own, link = f"/s/{quote(session['id'], safe='')}", session["link"]
        if link:
            action = f'<a class="row quiet" href="{_h(own)}">{_t(lang, N_("Details"))}</a>'
        else:
            action = _action(lang, session, csrf)
        title, facts = _h(session["title"]), _facts(lang, session)
        look, mark = _look(session), _session_mark(lang, session)
        tells = _tells(session["id"], csrf) if link else ""
        items.append(_item(link or own, title, facts, action, bool(link), look=look, mark=mark, tells=tells))
    return _list(items)


# What is said of a word of `remotelink.on_at_startup`. Nothing for "unset": it
# is not off, and what holds then is in no file.
REMOTE_CONTROL_OFF = {
    RC_OFF_MANAGED: N_(
        "Remote Control at startup is switched off by this machine's managed settings, so sessions "
        "started here can't be opened in the Claude app."
    ),
    RC_OFF: N_(
        "Remote Control isn't on at startup, so sessions started here can't be opened in the Claude app. "
        "Turn it on with /config in Claude Code."
    ),
}


def render_home(model: dict, lang: str) -> str:
    """The projects. *model*: its `csrf` field, `remote_control` (a word of
    `remotelink.on_at_startup`), and the `groups` in order, each with its `kind` and `name`,
    `last` (when something last happened in it, "" for never), how many of
    its sessions are `running` and `unread`, whether one is `busy`, and for a
    project the version of its `icon` ("" or absent for none: `_group_icon`)."""
    parts = []
    if model["remote_control"] in REMOTE_CONTROL_OFF:
        text = REMOTE_CONTROL_OFF[model["remote_control"]]
        parts.append(f'<p class="notice">{_t(lang, text)}</p>')
    items = []
    for group in model["groups"]:
        facts = [f"<span>{_h(group['last']) if group['last'] else _t(lang, N_('No sessions'))}</span>"]
        if group["running"]:
            facts.append(_chip("running", _t(lang, N_("{n} open"), n=group["running"])))
        if group["busy"]:  # the pole in a word, for who does not see it
            facts.append(_chip("working", _t(lang, N_("Working"))))
        if group["unread"]:
            facts.append(_chip("unread", _t(lang, N_("{count} unread"), count=group["unread"])))
        items.append(
            _item(
                group_path(group["kind"], group["name"]),
                _group_name(lang, group),
                "".join(facts),
                icon=_group_icon(group, lazy=True),
                look="busy" if group["busy"] else "",
            )
        )
    parts.append(_list(items))
    parts.append(f'<a class="row" href="/projects/new">{_t(lang, N_("Add project"))}</a>')
    # Who paired by the QR code never saw the pairing page's link to it.
    parts.append(f'<p class="dim"><a href="/cert">{_t(lang, N_("Trust this certificate"))}</a></p>')
    parts.append(_button(lang, "/logout", N_("Unpair this phone"), model["csrf"], quiet=True))
    return _page_named(lang, _t(lang, N_("Collins Projects")), "\n".join(parts), title="Collins")


# The boxes of the New session form, by the name of each: what it says.
BOXES = {
    "sandboxed": N_("Sandboxed"),
    "worktree": N_("Worktree"),
    "trust": N_("Trust this folder for Claude Code"),
}


def _box(lang: str, name: str, ticked: bool) -> str:
    checked = " checked" if ticked else ""
    return (
        f'<label class="box"><input type="checkbox" name="{name}" value="1"{checked}>'
        f"{_t(lang, BOXES[name])}</label>"
    )


def _model_option(model: dict, label: str, picked: str) -> str:
    """One model of the picker, with what the effort list needs of it; *label*
    is markup."""
    facts = ""
    if model["efforts"] is not None:
        facts += f' data-efforts="{_h(" ".join(model["efforts"]))}"'
    if model["own_effort"]:
        facts += f' data-default-effort="{_h(model["own_effort"])}"'
    chosen = " selected" if model["id"] == picked else ""
    return f'<option value="{_h(model["id"])}"{facts}{chosen}>{label}</option>'


def _model_picker(lang: str, form: dict) -> str:
    own = form["own_model"]
    name = _t(lang, N_("Default ({name})"), name=own["label"]) if own["label"] else _t(lang, N_("Default"))
    parts = [f'<label for="model">{_t(lang, N_("Model"))}</label>', '<select id="model" name="model">']
    parts.append(_model_option(own, name, form["model"]))
    for family in form["families"]:
        parts.append(f'<optgroup label="{_h(family["name"])}">')
        parts += [_model_option(model, _h(model["label"]), form["model"]) for model in family["models"]]
        parts.append("</optgroup>")
    return "\n".join([*parts, "</select>"])


def _effort_picker(lang: str, form: dict) -> str:
    """Every level, since with no script nothing here follows the model: the ones
    the model picked by now does not take say so, and the server refuses them."""
    models = [form["own_model"], *(model for family in form["families"] for model in family["models"])]
    runs = next((model for model in models if model["id"] == form["model"]), form["own_model"])
    texts = {
        "data-default-label": N_("Default ({level})"),
        "data-plain-label": N_("Default"),
        "data-none-label": N_("This model has no effort setting"),
    }
    said = " ".join(f'{name}="{_t(lang, text)}"' for name, text in texts.items())
    default = _t(lang, N_("Default"))
    if runs["own_effort"]:
        level = i18n.translate(EFFORT_LABELS[runs["own_effort"]], None, lang)
        default = _t(lang, N_("Default ({level})"), level=level)
    parts = [
        f'<label for="effort">{_t(lang, N_("Effort"))}</label>',
        f'<select id="effort" name="effort" {said}>',
        f'<option value="">{default}</option>',
    ]
    for level in EFFORT_LEVELS:
        label = _t(lang, EFFORT_LABELS[level])
        shown = label
        if runs["efforts"] is not None and level not in runs["efforts"]:
            name = i18n.translate(EFFORT_LABELS[level], None, lang)
            shown = _t(lang, N_("{level} (not for this model)"), level=name)
        chosen = " selected" if level == form["effort"] else ""
        parts.append(f'<option value="{level}" data-label="{label}"{chosen}>{shown}</option>')
    return "\n".join([*parts, "</select>"])


# Why a save made a draft of its own (`webdrafts.Saved.copied`), and that it is
# saved.
KEPT = {
    "changed": N_("This draft was changed somewhere else. Your text is saved as a new draft."),
    "gone": N_("This draft was started or deleted somewhere else. Your text is saved as a new draft."),
    "moved": N_("This draft was changed in Collins. Your text continues as a separate draft."),
}
SAVED = N_("Saved")
NOT_SAVED = N_("Not saved: {reason}")

NOT_LISTED = N_("This project is not on the list any more")


def _of_the_save(lang: str, form: dict, kept: str) -> tuple[str, str]:
    """The line beside the Start button and the frame over the form that say what
    became of what was written, each with the texts that the script puts there."""
    line = {
        "data-saving": N_("Saving…"),
        "data-saved": SAVED,
        "data-failed": NOT_SAVED,
        "data-offline": N_("no answer from Collins"),
        "data-refused": N_("Collins did not take it"),
        "data-unpaired": N_("this browser is no longer paired"),
    }
    texts = " ".join(f'{name}="{_t(lang, text)}"' for name, text in line.items())
    now = ""
    if form["unsaved"]:
        now = _t(lang, NOT_SAVED, reason=said(lang, form["unsaved"]))
    elif form["draft"] and kept:
        now = _t(lang, SAVED)
    whys = " ".join(f'data-{why}="{_t(lang, text)}"' for why, text in KEPT.items())
    why = _t(lang, KEPT[kept]) if form["draft"] and kept in KEPT else ""
    return (
        f'<p id="saved" class="dim" role="status" {texts}>{now}</p>',
        f'<p id="told" class="notice" role="status" {whys}{"" if why else " hidden"}>{why}</p>',
    )


def _new_session(lang: str, group: tuple[str, str], form: dict, kept: str, csrf: str) -> str:
    """The form that starts a session, or a chat (`weblaunch.Launcher.form`)."""
    here, chat, boxes = group_path(*group), group[0] == "chats", form["boxes"]
    saved, told = _of_the_save(lang, form, kept)
    parts = [
        f"<h2>{_t(lang, N_('New chat') if chat else N_('New session'))}</h2>",
        told,
        _notice(lang, form["notice"]) if form["notice"] else "",
        # A browser that put an old text back into the form would do it under the
        # `base` of a newer one, and save it over that.
        f'<form id="new" method="post" action="{_h(here)}/new" autocomplete="off" data-here="{_h(here)}"'
        f"{' data-unsaved' if form['unsaved'] else ''}>",
        _hidden("csrf", csrf),
        _hidden("chats", "1") if chat else _hidden("project", group[1]),
        _hidden("draft", form["draft"]),
        _hidden("base", form["base"]),
        _hidden("once", form["once"]),
        _hidden("boxes", " ".join(boxes)),
        *(_hidden(f"{slot}_touched", "1" if on else "") for slot, on in form["touched"].items()),
        f'<label for="prompt">{_t(lang, N_("Prompt"))}</label>',
        # The newline is not the prompt's: a browser drops the first of a textarea.
        # Nor is there a `maxlength`: a browser cuts a paste there and says nothing.
        # `weblaunch` counts what comes.
        f'<textarea id="prompt" name="prompt" rows="4" autocomplete="off" required>\n'
        f'{_h(form["prompt"])}</textarea>',
        f'<div class="pickers">\n<div>{_model_picker(lang, form)}</div>',
        f"<div>{_effort_picker(lang, form)}</div>\n</div>",
    ]
    parts += [_box(lang, name, boxes[name]) for name in ("sandboxed", "worktree") if name in boxes]
    if form["untrusted"] and (not form["notice"] or form["notice"][0] != form["untrusted"]):
        parts.append(f'<p class="dim">{_t(lang, form["untrusted"])}</p>')
    if "trust" in boxes:
        parts.append(_box(lang, "trust", boxes["trust"]))
    parts += [
        f'<button class="row">{_t(lang, N_("Start"))}</button>',
        saved,
        '<noscript><button class="row quiet" formaction="/drafts/save-form" formnovalidate>'
        f"{_t(lang, N_('Save draft'))}</button></noscript>",
        "</form>",
    ]
    return "\n".join(part for part in parts if part)


def _drafts(lang: str, group: tuple[str, str], drafts: list[dict]) -> list[str]:
    """What was written and not started: a draft opens in the form."""
    if not drafts:
        return []
    kind, name = group
    which = "chats=1" if kind == "chats" else f"project={quote(name, safe='', errors='surrogatepass')}"
    items = [
        _item(
            draft_path(group, draft["id"]),
            _h(draft_label(draft["text"], i18n.translate(N_("Draft"), None, lang))),
            _chip("draft", _t(lang, N_("Draft"))),
            f'<a class="row quiet" href="/drafts/{quote(draft["id"], safe="")}/delete?{_h(which)}">'
            f"{_t(lang, N_('Delete'))}</a>",
        )
        for draft in drafts
    ]
    return [f"<h2>{_t(lang, N_('Drafts'))}</h2>", _list(items)]


def render_group(model: dict, lang: str) -> str:
    """The sessions of a project, or of a group that is none. *model*: `csrf`,
    the group's `kind` and `name`, a project's `icon` (as `render_home` has it),
    its New session `form` (None for a button that
    leads to it, and in Favorites, where nothing starts), its `drafts` (each an
    `id` and its `text`), what the address says of the one in the form (`kept`: a
    word of `KEPT`, or "saved"), and the `sessions` of this `page` of `pages`, in
    their order (`render_session` says what one is)."""
    here, csrf = group_path(model["kind"], model["name"]), model["csrf"]
    group, form = (model["kind"], model["name"]), model["form"]
    parts = []
    if form is not None:
        parts.append(_new_session(lang, group, form, model["kept"], csrf))
    elif model["kind"] != "fav":
        label = N_("New chat") if model["kind"] == "chats" else N_("New session")
        parts.append(f'<a class="row" href="{_h(new_path(group))}">{_t(lang, label)}</a>')
    if parts:  # all but Favorites
        parts += _drafts(lang, group, model["drafts"])
        parts.append(f"<h2>{_t(lang, N_('Sessions'))}</h2>")
    if model["sessions"]:
        parts.append(_sessions(lang, model["sessions"], csrf))
    else:
        parts.append(f'<p class="dim">{_t(lang, N_("No sessions"))}</p>')
    page, pages = model["page"], model["pages"]
    if pages > 1:
        newer = f'<a href="{_h(here)}?page={page - 1}">{_t(lang, N_("Newer"))}</a>' if page > 1 else ""
        older = f'<a href="{_h(here)}?page={page + 1}">{_t(lang, N_("Older"))}</a>' if page < pages else ""
        where = _t(lang, N_("Page {page} of {pages}"), page=page, pages=pages)
        parts.append(f'<nav class="pages"><span>{newer}</span>{where}<span>{older}</span></nav>')
    script = '<script src="/static/newsession.js" defer></script>\n' if form is not None else ""
    if any(session["link"] for session in model["sessions"]):
        script += OPENED_SCRIPT
    back = _back("/", _t(lang, N_("Projects")))
    name = _group_name(lang, model)
    return _page_named(
        lang, _group_icon(model) + name, "\n".join(parts), back, script, title=f"{name} · Collins"
    )


def render_session(model: dict, lang: str) -> str:
    """One session. *model*: `csrf`, the `group` its page leads back to (`kind`
    and `name`) and the `session`: `id`, `title`, `subtitle`, `preview`, the
    flags `running`, `busy`, `unread`, `waiting` and `interrupted`, its `link` ("" for none),
    whether it is `resumable`, its pull requests `prs` (each a `url`, `slug`, `title`,
    `state`, `badge`, and what is `standing` and its `checks`, msgids with their args)
    and the one mark a row has for them, `pr_state` and `pr_badge`."""
    session, group = model["session"], model["group"]
    parts = [f'<p class="facts">{_facts(lang, session)}</p>']
    if session["preview"]:
        parts.append(f"<blockquote>{_h(session['preview'])}</blockquote>")
    if session["running"] and not session["link"]:
        text = N_("It has no Remote Control link, so the Claude app cannot open it.")
        parts.append(f'<p class="dim">{_t(lang, text)}</p>')
    parts.append(_action(lang, session, model["csrf"]))
    parts += _pull_requests(lang, session["prs"])
    attachments = f'<a class="row quiet" href="{_h(attachments_path(session["id"]))}">'
    parts.append(f"{attachments}{_t(lang, ATTACHMENTS)}</a>")
    back = _back(group_path(group["kind"], group["name"]), _group_name(lang, group))
    script = OPENED_SCRIPT if session["link"] else ""
    return _page_named(lang, _h(session["title"]), "\n".join(parts), back, script)


# -- a session's attachments ------------------------------------------------------------

ATTACHMENTS = N_("Attachments")


def attachments_path(session_id: str) -> str:
    return f"/s/{quote(session_id, safe='')}/attachments"


def _size(size: int) -> str:
    for unit in ("B", "kB", "MB", "GB"):
        if size < 1000 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" or size >= 10 else f"{size:.1f} {unit}"
        size /= 1000
    return ""


def render_attachments(model: dict, lang: str) -> str:
    """The attachments of a session, each opened beside the page. *model*: the
    session's `id` and `title`, and its `attachments`, each a `ref`, `name`,
    `label` (what was said of it), `from` (a web picture's host), `when`, `size`
    (None where it is not known) and `state`: "shown" by a browser, a "file" to
    download, too "large" to send, or "gone"."""
    path, items = attachments_path(model["id"]), []
    for one in model["attachments"]:
        facts = [one["label"], one["from"], "" if one["size"] is None else _size(one["size"]), one["when"]]
        facts = [_h(fact) for fact in facts if fact]
        href, action = "", ""
        if one["state"] == "gone":
            facts.append(_t(lang, N_("No longer there")))
        elif one["state"] == "large":
            facts.append(_t(lang, N_("Too large to open here")))
        else:
            href = f"{path}/{one['ref']}"
            saved = f"{href}?download=1"
            action = f'<a class="row quiet" href="{_h(saved)}">{_t(lang, N_("Download"))}</a>'
            if one["state"] == "file":
                href = saved
        spans = "".join(f"<span>{fact}</span>" for fact in facts)
        if href:
            items.append(_item(href, _h(one["name"]), spans, action, away=one["state"] == "shown"))
        else:
            name = f'<span class="name">{_h(one["name"])}</span>'
            text = f'<span class="open">{name}<span class="facts">{spans}</span></span>'
            items.append(f'<li class="item ended">{text}</li>')
    text = N_("None yet. Images the session shows or mentions and files it sends you will be here.")
    body = _list(items) if items else f'<p class="dim">{_t(lang, text)}</p>'
    back = _back(f"/s/{quote(model['id'], safe='')}", _h(model["title"]))
    return _page_named(lang, _t(lang, ATTACHMENTS), body, back)


# -- what was started ------------------------------------------------------------------

REFRESH_S = 2

# Said after a minute with no link, of a word of `remotelink.on_at_startup`.
NO_LINK = {
    **REMOTE_CONTROL_OFF,
    RC_UNSET: N_(
        "Remote Control may not be on for this session. Set it at startup with /config in Claude Code."
    ),
}


def render_launch(model: dict, lang: str) -> str:
    """What came of a start. *model*: the `group` it leads back to, whether it is
    a session `resumed`, its `state`
    ("queued", "starting", "running", "link" or "failed", with the `text` for
    that: a msgid and its args), its `link`, whether it is `slow` (a minute, and
    the page no longer looks again), whether its prompt was `kept` as a draft (None
    for one that is typed or yet to be; False for a draft that could not be written,
    with the `prompt` then, which is nowhere else),
    the id of its `session` once that has a page, and `remote_control` (a word
    of `remotelink.on_at_startup`)."""
    state, slow, parts = model["state"], model["slow"], []
    looks = False
    if state == "failed":
        parts.append(_notice(lang, model["text"]))
    elif state == "link":
        parts.append(_paragraph(lang, N_("Started.")))
        parts.append(_action(lang, {"id": model["session"], "link": model["link"]}, model["csrf"]))
    elif state == "running" and slow:
        parts.append(_paragraph(lang, N_("Started, but no Remote Control link yet")))
        if model["remote_control"] in NO_LINK:
            parts.append(f'<p class="notice">{_t(lang, NO_LINK[model["remote_control"]])}</p>')
    elif state == "starting" and slow:
        text = N_(
            "Still starting. Claude Code may be waiting for an answer in its terminal: open the session in a "
            "Collins window to see. Your prompt is kept as a draft if it can't be typed."
        )
        if model["resumed"]:  # with no prompt
            text = N_(
                "Still starting. Claude Code may be waiting for an answer in its terminal: open the session "
                "in a Collins window to see."
            )
        parts.append(_paragraph(lang, text))
    else:
        looks = model["kept"] is not False  # nobody copies off a page that reloads
        text = N_("Started. Waiting for Remote Control…") if state == "running" else N_("Starting…")
        parts.append(_paragraph(lang, text))
    if model["kept"]:
        text = N_("Your prompt is kept as a draft, on the project's page and in every Collins window.")
        parts.append(_paragraph(lang, text))
    elif model["kept"] is False:
        text = N_("Your prompt could not be saved as a draft. Copy it from here:")
        parts.append(f'<label for="prompt">{_t(lang, text)}</label>')
        parts.append(f'<textarea id="prompt" rows="8" readonly>\n{_h(model["prompt"])}</textarea>')
    if model["session"] and not looks:
        href = f"/s/{quote(model['session'], safe='')}"
        parts.append(f'<p><a href="{href}">{_t(lang, N_("Show the session"))}</a></p>')
    group = model["group"]
    back = _back(group_path(group["kind"], group["name"]), _group_name(lang, group))
    head = f'<meta http-equiv="refresh" content="{REFRESH_S}">\n' if looks else ""
    if state == "link" and model["session"]:
        head += OPENED_SCRIPT
    heading = N_("New chat") if group["kind"] == "chats" else N_("New session")
    if model["resumed"]:
        heading = N_("Resume session")
    return _page_named(lang, _t(lang, heading), "\n".join(parts), back, head)


def render_unsent(model: dict, lang: str) -> str:
    """A `prompt` for a project that is not on the list any more."""
    text = N_("This project is not on the list any more, so nothing was started. Your prompt:")
    body = f"{_paragraph(lang, text)}\n<blockquote>{_h(model['prompt'])}</blockquote>"
    return _page_named(lang, _t(lang, N_("Not started")), body, _back("/", _t(lang, N_("Projects"))))


def render_delete_draft(model: dict, lang: str) -> str:
    """Asks before a draft is deleted, since there is no way back. *model*:
    `csrf`, the draft's `id`, its `text` and its `base` (what the page saw of it),
    its `group`, and whether it was `changed` since it was asked before."""
    group = model["group"]
    label = draft_label(model["text"], i18n.translate(N_("Draft"), None, lang))
    which = _hidden("chats", "1") if group["kind"] == "chats" else _hidden("project", group["name"])
    parts = [
        _notice(lang, (N_("This draft changed since you opened it."), {})) if model["changed"] else "",
        f"<blockquote>{_h(label)}</blockquote>",
        f'<form method="post" action="/drafts/{quote(model["id"], safe="")}/delete">',
        _hidden("csrf", model["csrf"]),
        which,
        _hidden("base", model["base"]),
        f'<button class="row">{_t(lang, N_("Delete"))}</button>',
        "</form>",
    ]
    back = _back(group_path(group["kind"], group["name"]), _group_name(lang, group))
    heading = _t(lang, N_("Delete draft?"))
    return _page_named(lang, heading, "\n".join(part for part in parts if part), back)


def render_add_project(model: dict, lang: str) -> str:
    """The form that puts a folder in the list. *model*: `csrf`, the `path` and
    `trust` as they were sent, and the `notice` that says what is wrong."""
    where = N_("Its whole path on the machine Collins runs on: ~/dev/thing, say.")
    parts = [
        _notice(lang, model["notice"]) if model["notice"] else "",
        '<form method="post" action="/projects/new">',
        _hidden("csrf", model["csrf"]),
        f'<label for="path">{_t(lang, N_("Folder"))}</label>',
        f'<input type="text" id="path" name="path" value="{_h(model["path"])}" autocapitalize="none" '
        'autocorrect="off" spellcheck="false" required>',
        f'<p class="dim">{_t(lang, where)}</p>',
        _box(lang, "trust", model["trust"]),
        f'<p class="dim">{_t(lang, N_("Claude Code runs only in folders you trust."))}</p>',
        f'<button class="row">{_t(lang, N_("Add project"))}</button>',
        "</form>",
    ]
    back = _back("/", _t(lang, N_("Projects")))
    return _page_named(lang, _t(lang, N_("Add project")), "\n".join(part for part in parts if part), back)


# -- for what went wrong ---------------------------------------------------------------


_ERRORS = {
    400: (N_("Bad request"), N_("Collins could not read what was sent.")),
    403: (N_("Not accepted"), N_("This page is out of date. Open it again and retry.")),
    404: (N_("Page not found"), N_("There is nothing at this address.")),
    405: (N_("Method not allowed"), N_("This page cannot be asked for in that way.")),
    411: (N_("Length required"), N_("The request did not say how long it is.")),
    413: (N_("Too much text"), N_("The request is longer than Collins accepts.")),
    429: (N_("Too many requests"), N_("Wait a moment, then try again.")),
    502: (N_("Not fetched"), N_("Collins could not get this picture from its address.")),
    500: (N_("Something went wrong"), N_("Collins could not answer. Its log says why.")),
}


def render_unpaired(model: dict, lang: str) -> str:
    """Unpaired, but the disk still says otherwise."""
    text = N_(
        "This phone is unpaired, but Collins could not write that down: its log says why. It tries again "
        "every minute. If it is killed before it can, the phone may count as paired again when it starts."
    )
    return _page(lang, _ERRORS[500][0], _paragraph(lang, text))


def render_error(model: dict, lang: str) -> str:
    """The page of an error. *model*: its `status`."""
    title, text = _ERRORS.get(model["status"], _ERRORS[500])
    return _page(lang, title, _paragraph(lang, text))
