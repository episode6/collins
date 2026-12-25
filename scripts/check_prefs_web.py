#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for Preferences' Web interface group (collins/websettings.py),
over a scratch service that listens on loopback and has two phones paired.

- the group is there on a service with the `web` family, its status says where it
  listens and with which certificate, and a problem shown goes away once the
  setting is right again;
- it is asked about only while the group is on screen;
- the phones are listed, the last seen first, a name being text and no markup;
  Revoke puts one out, Revoke all the rest, and the file has none left;
- a renewal changes the fingerprint and unpairs nobody, one that fails says so
  and one that is refused does too;
- the pair dialog draws the QR code of a stubbed reply, module for module and in
  black on white, and hides it once the code has expired;
- without the family there is no group and no request, in a dialog that was open
  when it went as in a new one.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_prefs_web.py

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import io
import json
import os
import socket
import sys
import tempfile
import time

E2E = tempfile.mkdtemp(prefix="collins-prefsweb-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CLAUDE_CREDENTIALS"] = f"{E2E}/credentials.json"  # there is none
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_WEB_DIR"] = f"{E2E}/web"
os.environ["COLLINS_USAGE_FIXTURE"] = f"{E2E}/usage-fixture.json"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["LANG"] = "C"  # the check reads English titles
os.environ["SHELL"] = "/bin/sh"
os.environ.pop("COLLINS_OPENSSL", None)

LOOPBACK = "127.0.0.1"
with socket.socket() as probe:
    probe.bind((LOOPBACK, 0))
    PORT = probe.getsockname()[1]

for path in ("chats", "bin", "projects", "config/collins", "web"):
    os.makedirs(f"{E2E}/{path}", exist_ok=True)
os.chmod(f"{E2E}/web", 0o700)
NASTY = "<b>Old</b> & phone"
NOW = int(time.time())
DEVICES = {
    "a" * 16: {"name": NASTY, "last_seen": NOW - 86400},
    "b" * 16: {"name": "Tablet", "last_seen": NOW - 60},
}
for row in DEVICES.values():
    row.update(token_sha256="0" * 64, created=NOW - 90000, source="192.0.2.31")
with open(f"{E2E}/web/devices.json", "w", encoding="utf-8") as fh:
    json.dump(DEVICES, fh)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/usage-fixture.json", "w", encoding="utf-8") as fh:
    json.dump({"limits": [], "extra_usage": {"is_enabled": False}}, fh)
SETTINGS = {
    "title_model": "none", "show_usage_panel": False, "language": "", "welcome_seen": True,
    "gh_welcome_dismissed": True, "web_enabled": True, "web_bind": LOOPBACK, "web_port": PORT,
    "web_allowed_sources": LOOPBACK,
}  # fmt: skip
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump({"settings": SETTINGS}, fh)
with open(f"{E2E}/bin/claude", "w", encoding="utf-8") as fh:
    fh.write("#!/bin/sh\nexit 0\n")
os.chmod(f"{E2E}/bin/claude", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import cairo  # noqa: E402
import e2e_service  # noqa: E402
from gi.repository import Adw, GLib, Graphene, Gtk  # noqa: E402

from collins import apilink, i18n, qrrender, websettings  # noqa: E402
from collins.api import protocol  # noqa: E402
from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402

PASSED = 0
FAILED = 0
WAIT_S = 30.0  # openssl on a busy runner


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}")


def wait(predicate, timeout_s: float = WAIT_S) -> bool:
    return e2e_service.wait_until(predicate, timeout_s=timeout_s)


class Asked:
    """What of the family this window sends, and canned answers in place of the
    service's: a reply, or a `RequestRefused`."""

    def __init__(self, link) -> None:
        self.types: list[str] = []
        self.canned: dict = {}
        self._send = link.send
        link.send = self.send

    def send(self, message, on_reply=None, on_refused=None):
        kind = message["t"]
        if kind.startswith("web."):
            self.types.append(kind)
        answer = self.canned.get(kind)
        if answer is None:
            return self._send(message, on_reply, on_refused)
        land = on_refused if isinstance(answer, apilink.RequestRefused) else on_reply
        GLib.idle_add(lambda: land(answer) and False, priority=GLib.PRIORITY_DEFAULT)
        return None


def labels_under(widget):
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Label):
            yield child.get_text()
        yield from labels_under(child)
        child = child.get_next_sibling()


def saved_devices() -> dict:
    with open(f"{E2E}/web/devices.json", encoding="utf-8") as fh:
        return json.load(fh)


def open_group(win):
    """Preferences on the Web interface group, as the menu item opens it."""
    win._show_preferences("web")
    dialog = win._preferences
    return dialog, getattr(dialog, "_web_rows", None)


def on_top(win, kind):
    """The dialog over the others, once it is of *kind*."""
    wait(lambda: isinstance(win.get_visible_dialog(), kind))
    return win.get_visible_dialog()


# -- the steps ---------------------------------------------------------------


def step_status(win, dialog, rows) -> None:
    status = rows.status_row
    where = f"Listening on https://{LOOPBACK}:{PORT}/"
    wait(lambda: where in status.get_subtitle())
    lines = status.get_subtitle().split("\n")
    check("the status says where it listens", lines[0] == where, lines)
    check(
        "with which certificate, and until when",
        lines[1] == f"Certificate (SHA-256): {rows.status['cert_sha256']}"
        and lines[2].startswith("The certificate is good until 20"),
        lines,
    )
    check("and nothing is wrong", not rows._warning.get_visible() and len(lines) == 3, lines)
    check("a phone can be paired, the certificate renewed",
          rows.pair_button.get_sensitive() and rows.renew_button.get_sensitive())  # fmt: skip
    dialog._web_sources_row.set_text("")
    dialog._web_sources_row.emit("apply")
    wait(lambda: "Refusing everybody" in status.get_subtitle())
    check("a problem is a sentence", "no source is allowed yet" in status.get_subtitle(), status.get_subtitle())
    check("with a warning", rows._warning.get_visible())
    dialog._web_sources_row.set_text(LOOPBACK)
    dialog._web_sources_row.emit("apply")
    wait(lambda: "Refusing" not in status.get_subtitle())
    check("which goes when it is put right", status.get_subtitle().split("\n") == lines, status.get_subtitle())
    dialog._web_enabled_row.set_active(False)
    wait(lambda: status.get_subtitle() == "Off")
    check("switched off, that is all it says", status.get_subtitle() == "Off", status.get_subtitle())
    check("and there is nothing to pair with or to renew",
          not rows.pair_button.get_sensitive() and not rows.renew_button.get_sensitive())  # fmt: skip
    dialog._web_enabled_row.set_active(True)
    wait(lambda: where in status.get_subtitle())
    check("and on again", where in status.get_subtitle(), status.get_subtitle())


def step_polling(asked, dialog) -> None:
    asked.types.clear()
    wait(lambda: "web.status" in asked.types)
    check("it is asked about while it is shown", asked.types == ["web.status"], asked.types)
    dialog._view_stack.set_visible_child(dialog._device_page)
    e2e_service.settle()
    asked.types.clear()
    e2e_service.settle((websettings.POLL_S + 1) * 1000)
    check("and not with the other page shown", asked.types == [], asked.types)
    dialog._view_stack.set_visible_child(dialog._service_page)
    wait(lambda: asked.types)
    check("but at once when it is back", asked.types == ["web.status"], asked.types)


def step_devices(win, rows) -> None:
    listed = rows._device_rows
    wait(lambda: len(listed) == 2)
    titles = [row.get_title() for row in listed.values()]
    check("the phones, the last seen first", titles == ["Tablet", NASTY], titles)
    check("a name is text", NASTY in list(labels_under(listed["a" * 16])), list(labels_under(listed["a" * 16])))
    check("where it was paired from", "from 192.0.2.31" in listed["b" * 16].get_subtitle())
    rows.devices_row.set_expanded(True)
    e2e_service.settle()
    rows._device_rows["a" * 16].revoke_button.grab_focus()
    rows._device_rows["a" * 16].revoke_button.emit("clicked")
    wait(lambda: list(rows._device_rows) == ["b" * 16])
    check("Revoke puts one out", list(rows._device_rows) == ["b" * 16], list(rows._device_rows))
    check("on the service too", list(saved_devices()) == ["b" * 16], saved_devices())


def step_first_certificate(asked, rows) -> None:
    """Renew where none could be made yet, so that nothing listens; and what the
    other buttons are then."""
    listening = rows.status
    none = {**listening, "listening": False, "url": "", "cert_sha256": "", "cert_expires": 0, "problem": "openssl"}

    def shows(status) -> None:
        asked.canned["web.status"] = status
        rows.refresh()
        wait(lambda: rows.status == status)

    def making() -> bool:
        return rows.renew_row.get_subtitle() == "Making another…" and not rows.renew_button.get_sensitive()

    shows(none)
    asked.canned["web.renew-cert"] = {}
    asked.canned["web.status"] = starting = {**none, "problem": ""}
    rows._renew()
    rows._on_status(none)  # asked for before the click
    check("the last failure does not end the renewal", making(), rows.renew_row.get_subtitle())
    wait(lambda: rows.status == starting)
    check("nor does the wait for this one", making() and rows._busy(), rows.renew_row.get_subtitle())
    shows(none)
    check("which ends as this one fails", not making() and rows.renew_button.get_sensitive())
    rows._shown = False  # no dialog over this
    rows._on_paired({})
    rows._shown = True
    check("no code is to be had while nothing listens", not rows.pair_button.get_sensitive())
    button, has = rows._device_rows["b" * 16].revoke_button, apilink.has
    apilink.has = lambda _cap: False
    button.emit("clicked")
    apilink.has = has
    check("a Revoke that was not sent can be pressed again",
          button.get_sensitive() and asked.types.count("web.revoke") == 1, asked.types)  # fmt: skip
    del asked.canned["web.renew-cert"]
    shows(listening)


def step_renewal(win, asked, rows) -> None:
    before = rows.status["cert_sha256"]
    rows.renew_button.emit("clicked")
    confirm = on_top(win, Adw.AlertDialog)
    check("a renewal is asked about, with who has to trust it again",
          "Every phone shows a warning" in confirm.get_body() and "paired now: 1." in confirm.get_body(),
          confirm.get_body())  # fmt: skip
    confirm.emit("response", "cancel")
    confirm.force_close()
    e2e_service.settle()
    check("Cancel renews nothing", "web.renew-cert" not in asked.types)
    rows.renew_button.emit("clicked")
    confirm = on_top(win, Adw.AlertDialog)
    confirm.emit("response", "go")
    confirm.force_close()
    check("and until it is there, no second one", not rows.renew_button.get_sensitive())
    wait(lambda: rows.status["cert_sha256"] != before)
    said = rows.status_row.get_subtitle()
    check("another certificate is served", rows.status["cert_sha256"] != before and rows.status["listening"], said)
    check("which says that it changed", "every phone has to trust this one" in said, said)
    check("with the phone still paired", list(rows._device_rows) == ["b" * 16] and len(saved_devices()) == 1)
    wait(rows.renew_button.get_sensitive)
    check("and it can be renewed again", rows.renew_button.get_sensitive())

    asked.canned["web.status"] = {**rows.status, "problem": "openssl", "detail": ""}
    rows.refresh()
    wait(lambda: "could not be renewed" in rows.status_row.get_subtitle())
    said = rows.status_row.get_subtitle()
    check("one that failed says that the old one stays",
          said.startswith("Listening on") and "openssl is not installed. The old one stays" in said, said)  # fmt: skip
    step_first_certificate(asked, rows)
    asked.canned["web.status"] = {**rows.status, "problem": "", "devices_unsaved": True}
    rows.refresh()
    wait(lambda: "A revoke is not saved yet" in rows.status_row.get_subtitle())
    said = rows.status_row.get_subtitle()
    check("so does a revoke that is not on disk", "A revoke is not saved yet" in said, said)
    check("which is a warning", rows._warning.get_visible())
    soon = time.time() + 20 * 86400
    asked.canned["web.status"] = {**rows.status, "problem": "", "devices_unsaved": False, "cert_expires": soon}
    rows.refresh()
    wait(lambda: "runs out on" in rows.status_row.get_subtitle())
    check("one about to run out is a warning",
          rows._warning.get_visible() and "renew it before then" in rows.renew_row.get_subtitle(),
          rows.renew_row.get_subtitle())  # fmt: skip
    asked.canned["web.renew-cert"] = apilink.RequestRefused("refused", "Not {what}", {"what": "today"})
    rows._renew()
    refusal = on_top(win, Adw.AlertDialog)
    check("a refusal is said in its words", refusal.get_body() == "Not today", refusal.get_body())
    refusal.force_close()
    e2e_service.settle()
    asked.canned.clear()
    rows.refresh()
    wait(lambda: "runs out on" not in rows.status_row.get_subtitle())


def drawn(qr, count: int) -> list[str]:
    """What is on the screen where the widget *qr* is, read back a module at a
    time: rendered as the window renders it, not by a call to its drawing."""
    width, height = qr.get_width(), qr.get_height()
    snapshot = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(qr).snapshot(snapshot, width, height)
    whole = Graphene.Rect().init(0, 0, width, height)
    node = snapshot.to_node()
    if node is None:
        return []
    texture = qr.get_native().get_renderer().render_texture(node, whole)
    surface = cairo.ImageSurface.create_from_png(io.BytesIO(texture.save_to_png_bytes().get_data()))
    picture = cairo.ImageSurface(cairo.FORMAT_RGB24, width, height)
    paint = cairo.Context(picture)
    paint.set_source_rgb(0.5, 0.5, 0.5)  # what is not drawn is neither
    paint.paint()
    paint.set_source_surface(surface)
    paint.paint()
    picture.flush()
    data, stride, module = picture.get_data(), picture.get_stride(), width // count
    colours = {b"\x00\x00\x00": "1", b"\xff\xff\xff": "0"}
    middle = [index * module + module // 2 for index in range(count)]
    return ["".join(colours.get(bytes(data[y * stride + x * 4 :][:3]), "?") for x in middle) for y in middle]


def step_pairing(win, asked, rows) -> None:
    code = "7K3M-9QXV"
    url = f"https://192.0.2.10:7443/pair?code={code}"
    pair = {"code": code, "url": url, "expires": time.time() + 600, "qr": qrrender.matrix(url), "paused": 0}
    asked.canned["web.pair"] = {**pair, "paused": 61}
    rows.pair_button.emit("clicked")
    dialog = on_top(win, websettings.PairDialog)
    check("Pair opens its dialog", isinstance(dialog, websettings.PairDialog), dialog)
    said = list(labels_under(dialog))
    for part in (url, code, rows.status["cert_sha256"]):
        check(f"with {part[:24]}, to be copied", part in said, said)
    selectable = [label.get_text() for label in dialog.labels if label.get_selectable()]
    check("and nothing else selectable", selectable == [url, code, rows.status["cert_sha256"]], selectable)
    check("it says that pairing is paused", any("another 2 min" in text for text in said), said)
    side = dialog.qr.get_content_width()
    wait(lambda: dialog.qr.get_mapped() and dialog.qr.get_height() >= side)
    check("the QR code is on the page, square, on whole pixels",
          dialog.qr.get_mapped() and side == dialog.qr.get_content_height() and side % len(pair["qr"]) == 0
          and dialog.qr.get_width() >= side and dialog.qr.get_height() >= side,
          (side, dialog.qr.get_width(), dialog.qr.get_height()))  # fmt: skip
    shown = []

    def painted() -> bool:
        shown[:] = drawn(dialog.qr, len(pair["qr"]))
        return shown == pair["qr"]

    wait(painted, 10.0)  # the dialog fades in
    check("and is the reply's, black on white", shown == pair["qr"], shown[:3])
    GLib.source_remove(dialog._expiry)
    dialog._expired()
    check("an expired code is not shown", not dialog.qr.get_mapped() and "has expired" in dialog.get_body())
    dialog.force_close()
    wait(lambda: win.get_visible_dialog() is not dialog)
    asked.canned["web.pair"] = pair
    rows.pair_button.emit("clicked")
    dialog = on_top(win, websettings.PairDialog)
    check("another is another dialog, not paused", not any("paused" in text for text in labels_under(dialog)))
    dialog.close()
    wait(lambda: dialog._expiry == 0)
    check("closing it ends its clock", dialog._expiry == 0)
    asked.canned["web.pair"] = apilink.RequestRefused("refused", "The web interface is not listening", {})
    wait(lambda: win.get_visible_dialog() is win._preferences)
    rows.pair_button.emit("clicked")
    refusal = on_top(win, Adw.AlertDialog)
    check("a refusal is said", refusal.get_body() == "The web interface is not listening", refusal.get_body())
    refusal.force_close()
    wait(lambda: win.get_visible_dialog() is win._preferences)
    asked.canned.clear()


def step_revoke_all(win, rows) -> None:
    rows.revoke_all_button.emit("clicked")
    confirm = on_top(win, Adw.AlertDialog)
    check("Revoke all says how many", "paired now: 1." in confirm.get_body(), confirm.get_body())
    confirm.emit("response", "go")
    confirm.force_close()
    wait(lambda: not rows._device_rows)
    check("and nobody is left", not rows._device_rows and saved_devices() == {}, saved_devices())
    check("with nothing to open or to revoke",
          rows.devices_row.get_subtitle() == "None" and not rows.revoke_all_button.get_visible()
          and not rows.devices_row.get_expanded())  # fmt: skip


def step_family(win, link, asked, dialog, rows) -> None:
    group = dialog._groups[("web", "service")]
    families = link.families
    link.families = families - {protocol.CAP_WEB}
    win.apply_families()
    check("a hello without the family hides the group", not group.get_visible())
    dialog._search_entry.set_text("phone")
    e2e_service.settle()
    check("from the search too", not group.get_visible())
    dialog._search_entry.set_text("")
    asked.types.clear()
    rows.refresh()
    rows._on_pair(rows.pair_button)
    rows._revoke("all")
    rows._renew()
    e2e_service.settle()
    check("and nothing of it is sent", asked.types == [], asked.types)
    link.families = families
    win.apply_families()
    check("the next one shows it again", group.get_visible())
    dialog.close()
    wait(lambda: win._preferences is None)
    wait(lambda: not rows._shown)
    check("closing Preferences ends the asking", rows._timer == 0 and not rows._shown)
    link.families = families - {protocol.CAP_WEB}
    asked.types.clear()
    dialog, rows = open_group(win)
    e2e_service.settle()
    check("Preferences opened without it has no group", rows is None and ("web", "service") not in dialog._groups)
    check("and asks nothing", asked.types == [], asked.types)
    dialog.close()
    link.families = families


def step_search(dialog, rows) -> None:
    for query, row in (("fingerprint", rows.status_row), ("qr", rows.pair_row), ("unpair", rows.devices_row),
                       ("expiry", rows.renew_row)):  # fmt: skip
        dialog._search_entry.set_text(query)
        wait(row.get_mapped, 5.0)
        check(f"searching for {query!r} finds {row.get_title()!r}", row.get_mapped())
    dialog._search_entry.set_text("")
    wait(rows.status_row.get_mapped, 5.0)


i18n.init(AppState().get_setting("language"))
e2e_service.start_service()
app = App()
exit_code = 1
tries = 0


def run() -> bool:
    global exit_code, tries
    tries += 1
    win = app.get_active_window()
    link = apilink.current()
    if win is None or link is None or not getattr(link, "connected", False):
        # Two minutes: a desktop portal that never answers holds a start for 25 s.
        if tries > 480:
            print("timed out waiting for the window", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    try:
        asked = Asked(link)
        dialog, rows = open_group(win)
        check("the group is there, its settings first",
              [row.get_title() for row in dialog._groups[("web", "service")].rows][-4:]
              == ["Status", "Pair a phone", "Paired phones", "Renew certificate"])  # fmt: skip
        step_status(win, dialog, rows)
        step_polling(asked, dialog)
        step_devices(win, rows)
        step_renewal(win, asked, rows)
        step_pairing(win, asked, rows)
        step_search(dialog, rows)
        step_revoke_all(win, rows)
        step_family(win, link, asked, dialog, rows)
        print(f"\n{PASSED} passed, {FAILED} failed")
        exit_code = 0 if FAILED == 0 else 1
    except Exception:
        import traceback

        traceback.print_exc()
    app.quit()
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, run)
app.run([])
sys.exit(exit_code)
