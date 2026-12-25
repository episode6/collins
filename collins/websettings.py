# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The rows of Preferences' Web interface group that show the service's word
and ask it for something: how the pages are doing, pairing a phone, the phones
that are paired, another certificate. The settings above them are prefs.py's.

Everything here is `web.status`, asked for while the group is on screen (`map`
to `unmap`) and never otherwise: every `POLL_S`, every `BUSY_POLL_S` while
something is under way on the service (it starts to listen, a certificate is
being made), and at once after whatever this page changed. No request waits: an
answer lands on the main loop, and the next one is asked for only then.

The words are `webstatus`'s. A phone chose its own name and the service may be
another machine's: every row here is plain text, no Pango markup. Each function
that asks the service for something asks `apilink.has` for the family first;
the group itself comes and goes with it (`PreferencesDialog.apply_families`).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Graphene, Gtk, Pango  # noqa: E402

from . import apilink, i18n, webauth, webstatus  # noqa: E402
from .api import protocol  # noqa: E402
from .i18n import _  # noqa: E402

POLL_S = 5
BUSY_POLL_S = 1
# How long a renewal is waited for: openssl has 30 s on the service.
RENEWAL_S = 60
# How long a pairing code is good for, counted here from its arrival: the
# service's clock may be another machine's.
CODE_LIFE_MS = webauth.CODE_LIFE_S * 1000
QR_SIDE = 240  # about: a whole number of pixels to a module


def _refusal(refused: apilink.RequestRefused) -> str:
    return i18n.translate(refused.msgid, refused.details)


def _colour(text: str) -> Gdk.RGBA:
    colour = Gdk.RGBA()
    colour.parse(text)
    return colour


class QrCode(Gtk.DrawingArea):
    """`web.pair`'s rows of modules, black on white in either scheme (a phone
    reads no inverted code), the light border they bring included, on whole
    pixels.

    Drawn as the widget's snapshot and not by a draw function: that one is
    handed a cairo context, which PyGObject cannot pass on without
    python3-gi-cairo, and the .deb asks for no such thing. The code would be a
    blank square there."""

    def __init__(self, rows: list[str]) -> None:
        self.rows = rows
        side = max(2, QR_SIDE // len(rows)) * len(rows)
        super().__init__(
            accessible_role=Gtk.AccessibleRole.IMG,
            content_width=side, content_height=side,
            halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
        )  # fmt: skip
        self.update_property([Gtk.AccessibleProperty.LABEL], [_("QR code of the address")])

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        count = len(self.rows)
        module = max(1, min(self.get_width(), self.get_height()) // count)
        side = module * count
        left, top = (self.get_width() - side) // 2, (self.get_height() - side) // 2
        light, dark = _colour("white"), _colour("black")
        snapshot.append_color(light, Graphene.Rect().init(left, top, side, side))
        for y, row in enumerate(self.rows):
            for x, bit in enumerate(row[:count]):
                if bit == "1":
                    at = Graphene.Rect().init(left + x * module, top + y * module, module, module)
                    snapshot.append_color(dark, at)


class PairDialog(Adw.AlertDialog):
    """What `web.pair` answered, for a phone to scan or a person to type: the
    code is good once and for ten minutes, and the picture goes with it."""

    def __init__(self, pair: dict, status: dict) -> None:
        super().__init__(
            heading=_("Pair a phone"),
            body=_("Scan the QR code with the phone, or open the address on it. It expires in 10 minutes."),
        )
        self.add_response("close", _("Close"))
        self.set_close_response("close")
        self.qr = QrCode(list(pair["qr"]))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(self.qr)
        self.labels: list[Gtk.Label] = []
        self._line(box, _("Address"), pair["url"])
        self._line(box, _("Code"), pair["code"])
        if status.get("cert_sha256"):
            self._line(box, _("Certificate (SHA-256)"), status["cert_sha256"])
        if status.get("url"):
            first = _("The first time, open {url} on the phone: it says how to trust the certificate")
            self._line(box, "", first.format(url=f"{status['url']}cert"))
        if webstatus.replaced_text(status):
            self._line(box, "", webstatus.replaced_text(status))
        if pair["paused"]:
            paused = _("Pairing is paused for another {minutes} min: wrong codes were tried")
            said = self._line(box, "", paused.format(minutes=math.ceil(pair["paused"] / 60)))
            said.add_css_class("warning")
        self.set_extra_child(box)
        self._content = box
        self._expiry = GLib.timeout_add(CODE_LIFE_MS, self._expired, priority=GLib.PRIORITY_DEFAULT)
        self.connect("closed", self._on_closed)

    def _line(self, box: Gtk.Box, title: str, text: str) -> Gtk.Label:
        """A selectable *text* under its *title*, or alone. No markup: the
        address and the fingerprint are the service's."""
        held = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        label = Gtk.Label(
            label=text, selectable=bool(title), wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
            justify=Gtk.Justification.CENTER, max_width_chars=48,
        )  # fmt: skip
        if title:
            head = Gtk.Label(label=title)
            head.add_css_class("dim-label")
            head.add_css_class("caption")
            held.append(head)
            label.update_property([Gtk.AccessibleProperty.LABEL], [title])
        held.append(label)
        box.append(held)
        self.labels.append(label)
        return label

    def _expired(self) -> bool:
        self._expiry = 0
        self._content.set_visible(False)
        self.set_body(_("The code has expired. Close this and ask for another."))
        return GLib.SOURCE_REMOVE

    def _on_closed(self, _dialog) -> None:
        if self._expiry:
            GLib.source_remove(self._expiry)
            self._expiry = 0


class WebRows:
    """The four rows, kept in step with `web.status`. `rows` has them in the
    group's order; `follow(group)` ties the asking to its being on screen."""

    def __init__(self) -> None:
        self.status: dict | None = None  # the last answer
        self._asking = False
        self._again = False  # something changed while an answer was on its way
        self._timer = 0
        self._shown = False
        self._renewing_until = 0.0
        self._renewing_from = ""
        self._renewal_answered = False  # what is said from then on is about it
        self._device_rows: dict[str, Adw.ActionRow] = {}

        self.status_row = Adw.ActionRow(title=_("Status"), use_markup=False, subtitle_selectable=True)
        self.status_row.set_subtitle(_("Checking…"))
        self._warning = Gtk.Image(icon_name="dialog-warning-symbolic", visible=False)
        self._warning.add_css_class("warning")
        self.status_row.add_suffix(self._warning)

        self.pair_row = Adw.ActionRow(
            title=_("Pair a phone"),
            subtitle=_("Shows a code, good once, that lets one phone's browser in"),
        )
        self.pair_button = Gtk.Button(label=_("Pair…"), valign=Gtk.Align.CENTER, sensitive=False)
        self.pair_button.connect("clicked", self._on_pair)
        self.pair_row.add_suffix(self.pair_button)

        self.devices_row = Adw.ExpanderRow(title=_("Paired phones"), use_markup=False)
        self.revoke_all_button = Gtk.Button(label=_("Revoke all…"), valign=Gtk.Align.CENTER, visible=False)
        self.revoke_all_button.add_css_class("flat")
        self.revoke_all_button.connect("clicked", self._on_revoke_all)
        self.devices_row.add_suffix(self.revoke_all_button)

        self.renew_row = Adw.ActionRow(title=_("Renew certificate"))
        self.renew_button = Gtk.Button(label=_("Renew…"), valign=Gtk.Align.CENTER, sensitive=False)
        self.renew_button.connect("clicked", self._on_renew)
        self.renew_row.add_suffix(self.renew_button)
        self.rows = (self.status_row, self.pair_row, self.devices_row, self.renew_row)
        self._show_devices([])
        self._show_renewal()

    # -- asking

    def follow(self, group: Gtk.Widget) -> None:
        group.connect("map", self._on_map)
        group.connect("unmap", self._on_unmap)

    def _on_map(self, _group) -> None:
        self._shown = True
        self.refresh()

    def _on_unmap(self, _group) -> None:
        self._shown = False
        self._stop_timer()

    def _stop_timer(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def refresh(self) -> None:
        """Ask how it is doing, now; nothing while the group is not shown."""
        if not apilink.has(protocol.CAP_WEB):
            return
        self._stop_timer()
        if not self._shown:
            return
        if self._asking:
            self._again = True
            return
        link = apilink.current()
        if link is None:
            return
        self._asking, self._again = True, False
        link.send({"t": "web.status"}, self._on_status, self._on_no_status)

    def _on_status(self, status: dict) -> None:
        self.status = status
        self._show()
        self._answered()

    def _on_no_status(self, refused: apilink.RequestRefused) -> None:
        """No answer: what it said last is not shown as if it still held."""
        self.status = None
        self.status_row.set_subtitle(_("The service did not say: {error}").format(error=_refusal(refused)))
        self._warning.set_visible(True)
        self.pair_button.set_sensitive(False)
        self.renew_button.set_sensitive(False)
        self._answered()

    def _answered(self) -> None:
        self._asking = False
        if self._again:
            self.refresh()
        elif self._shown:
            seconds = BUSY_POLL_S if self._busy() else POLL_S
            self._timer = GLib.timeout_add_seconds(seconds, self._on_timer)

    def _on_timer(self) -> bool:
        self._timer = 0
        self.refresh()
        return GLib.SOURCE_REMOVE

    def _busy(self) -> bool:
        status = self.status or {}
        starting = status.get("enabled") and not status.get("listening") and not status.get("problem")
        return bool(starting) or self._renewing()

    # -- showing

    def _show(self) -> None:
        status, now = self.status, time.time()
        self._settle_renewal()
        self.status_row.set_subtitle("\n".join(webstatus.lines(status, now)))
        wrong = status["problem"] or webstatus.unsaved_text(status) or webstatus.expiry_text(status, now)
        self._warning.set_visible(bool(wrong))
        self.pair_button.set_sensitive(status["listening"])
        self._show_devices(webstatus.devices(status))
        self._show_renewal()

    def _show_devices(self, devices: list[dict]) -> None:
        count = len(devices)
        self.devices_row.set_subtitle(
            _("{count} of at most {most}. Each stays until it is revoked").format(
                count=count, most=webauth.DEVICES_MAX
            )
            if count
            else _("None")
        )
        self.revoke_all_button.set_visible(count > 0)
        if self.devices_row.get_enable_expansion() != (count > 0):
            self.devices_row.set_enable_expansion(count > 0)
            self.devices_row.set_expanded(False)  # enabling it opens it
        if [device["id"] for device in devices] != list(self._device_rows):
            self._rebuild_devices(devices)
        for device in devices:
            row = self._device_rows[device["id"]]
            row.set_title(device["name"])
            row.set_subtitle(webstatus.device_text(device))

    def _rebuild_devices(self, devices: list[dict]) -> None:
        """The rows again, in their order; the keyboard stays on the phone it
        was on, or on the list when that one is gone."""
        focused = next((key for key, row in self._device_rows.items() if row.get_focus_child()), None)
        for row in self._device_rows.values():
            self.devices_row.remove(row)
        self._device_rows = {}
        for device in devices:
            row = Adw.ActionRow(use_markup=False)
            row.revoke_button = Gtk.Button(label=_("Revoke"), valign=Gtk.Align.CENTER)
            row.revoke_button.add_css_class("flat")
            row.revoke_button.connect("clicked", self._on_revoke, device["id"])
            row.add_suffix(row.revoke_button)
            self.devices_row.add_row(row)
            self._device_rows[device["id"]] = row
        if focused is not None:
            row = self._device_rows.get(focused)
            (row.revoke_button if row is not None else self.devices_row).grab_focus()

    def _show_renewal(self) -> None:
        status = self.status or {}
        renewing = self._renewing()
        soon = webstatus.expiry_text(status, time.time())
        if renewing:
            text = _("Making another…")
        else:
            text = soon or _("Every phone has to trust the new one")
        self.renew_row.set_subtitle(text)
        (self.renew_row.add_css_class if soon else self.renew_row.remove_css_class)("warning")
        # What `web.renew-cert` is refused without: an address to make it for.
        able = status.get("enabled") and status.get("problem") not in ("bind", "port")
        self.renew_button.set_sensitive(bool(able) and not renewing)

    # -- pairing

    def _on_pair(self, button: Gtk.Button) -> None:
        if not apilink.has(protocol.CAP_WEB):
            return
        link = apilink.current()
        if link is None:
            return
        button.set_sensitive(False)  # one code for one click
        link.send({"t": "web.pair"}, self._on_paired, self._on_not_paired)

    def _on_paired(self, pair: dict) -> None:
        self.pair_button.set_sensitive(bool((self.status or {}).get("listening")))
        if self._shown:
            PairDialog(pair, self.status or {}).present(self.pair_row)

    def _on_not_paired(self, refused: apilink.RequestRefused) -> None:
        self._tell(_("No code to pair with"), _refusal(refused))
        self.refresh()  # and says why, and whether to ask again

    # -- the phones

    def _on_revoke(self, button: Gtk.Button, device: str) -> None:
        button.set_sensitive(not self._revoke(device))

    def _on_revoke_all(self, _button) -> None:
        count = len(self._device_rows)
        dialog = Adw.AlertDialog(
            heading=_("Revoke every phone?"),
            body=_("Phones paired now: {count}. Each has to be paired again to open the pages.").format(
                count=count
            ),
        )
        self._confirm(dialog, _("Revoke All"), lambda: self._revoke(protocol.WEB_EVERY_DEVICE))

    def _revoke(self, device: str) -> bool:
        """Whether it was asked for."""
        if not apilink.has(protocol.CAP_WEB):
            return False
        link = apilink.current()
        if link is None:
            return False
        asked = {"t": "web.revoke", "device": device}
        link.send(asked, lambda _reply: self.refresh(), self._on_not_revoked)
        return True

    def _on_not_revoked(self, refused: apilink.RequestRefused) -> None:
        for row in self._device_rows.values():
            row.revoke_button.set_sensitive(True)
        # Gone already is what was wanted: somebody else revoked it.
        if refused.error != protocol.ERROR_INVALID:
            self._tell(_("The revoke is not saved"), _refusal(refused))
        self.refresh()

    # -- the certificate

    def _on_renew(self, _button) -> None:
        dialog = Adw.AlertDialog(
            heading=_("Renew the certificate?"),
            body=_(
                "Every phone shows a warning in place of the pages until it trusts the new certificate, "
                "as it did the first one. Phones paired now: {count}. They stay paired."
            ).format(count=len(self._device_rows)),
        )
        self._confirm(dialog, _("Renew"), self._renew)

    def _renew(self) -> None:
        if not apilink.has(protocol.CAP_WEB):
            return
        link = apilink.current()
        if link is None:
            return
        self._renewing_from = (self.status or {}).get("cert_sha256", "")
        self._renewing_until = time.monotonic() + RENEWAL_S
        self._renewal_answered = False
        self._show_renewal()
        link.send({"t": "web.renew-cert"}, self._on_renewal, self._on_not_renewed)

    def _on_renewal(self, _reply: dict) -> None:
        self._renewal_answered = True
        self.refresh()

    def _on_not_renewed(self, refused: apilink.RequestRefused) -> None:
        self._renewing_until = 0.0
        self._show_renewal()
        self._tell(_("The certificate was not renewed"), _refusal(refused))
        self.refresh()

    def _renewing(self) -> bool:
        """Asked for, with neither another certificate nor a reason why not."""
        return time.monotonic() < self._renewing_until

    def _settle_renewal(self) -> None:
        """A `web.status` asked before the renewal was, and landing after the
        click, still has the last one's problem: answers keep their order, so
        what lands before the renewal's own is not about it."""
        if not self._renewal_answered:
            return
        status = self.status or {}
        if status.get("cert_sha256") != self._renewing_from or status.get("problem") in webstatus.NOT_RENEWED:
            self._renewing_until = 0.0

    # -- dialogs over the page

    def _confirm(self, dialog: Adw.AlertDialog, label: str, do: Callable[[], None]) -> None:
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("go", label)
        dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _dialog, response: do() if response == "go" else None)
        dialog.present(self.status_row)

    def _tell(self, heading: str, body: str) -> None:
        if not self._shown:
            return
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("close", _("Close"))
        dialog.set_close_response("close")
        dialog.present(self.status_row)
