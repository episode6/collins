#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check of the editor's Markdown preview (collins/mdpreview.py):
the footer's eye button shows for a Markdown file alone, swaps the source for
the rendered page and back, draws unsaved edits, follows a change on disk
with its scroll position kept, and yields to the source for a find or a
`path:line` open; a rename away from Markdown ends it.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_editor_preview.py
"""

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

_SCRATCH = tempfile.mkdtemp(prefix="collins-ep-")
_RUN = "r" + "".join(c for c in os.path.basename(_SCRATCH) if c.isalnum())
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{_RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = os.path.join(_SCRATCH, "projects")
os.environ["COLLINS_CLAUDE_CONFIG"] = os.path.join(_SCRATCH, "claude.json")
os.environ["COLLINS_CHATS_DIR"] = os.path.join(_SCRATCH, "chats")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_STATE_HOME"] = os.path.join(_SCRATCH, "state")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
os.makedirs(os.environ["COLLINS_PROJECTS_DIR"])
with open(os.environ["COLLINS_CLAUDE_CONFIG"], "w") as _fh:
    _fh.write("{}")

import e2e_service  # noqa: E402
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

Adw.init()

from collins import mdpreview, remotefiles  # noqa: E402
from collins.editor import EditorPane, GtkSource  # noqa: E402

PASSED = 0
FAILED = 0
FILLER = "\n\n".join(f"Paragraph {n}\nwrapped by hand." for n in range(120))
TEXT = f"---\nname: demo\n---\n\n# Title\n\nSome **bold** text.\n\n```python\nx = 1\n```\n\n{FILLER}\n"


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}")


def wait_for(condition, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def labels(preview) -> list[str]:
    return [w.get_text() for w in walk(preview) if isinstance(w, Gtk.Label)]


def codes(preview) -> list[str]:
    return [w.get_buffer().props.text for w in walk(preview) if isinstance(w, GtkSource.View)]


def write(path: str, text: str) -> None:
    with open(path, "w") as fh:
        fh.write(text)


def run(root: str) -> int:
    readme, code = os.path.join(root, "README.md"), os.path.join(root, "a.py")
    write(readme, TEXT)
    write(code, "x = 1\n")
    pane = EditorPane(root)
    pane.apply_settings({})
    window = Gtk.Window(default_width=900, default_height=700, child=pane)
    window.present()
    button = pane._preview_btn

    pane.open_file(code)
    check("no button for a Python file", not button.get_visible())
    pane.open_file(readme)
    opened = pane._open[readme]
    check("the read lands", wait_for(lambda: opened.filled))
    check("the button shows for a Markdown file", button.get_visible() and not button.get_active())
    check("which opens as its source", opened.view.get_mapped())

    button.set_active(True)
    preview = opened.preview
    check("the button shows the preview", wait_for(preview.get_mapped) and not opened.view.get_mapped())
    check("with the keyboard on it", window.get_focus() is preview, window.get_focus())
    check("headings and inline markup are drawn", {"Title", "Some bold text."} <= set(labels(preview)))
    check("a hand-wrapped paragraph is one line", "Paragraph 0 wrapped by hand." in labels(preview))
    check("front matter and a fence are code", codes(preview) == ["name: demo", "x = 1"], codes(preview))
    check("the cursor's place is blank", pane._status_cursor.get_text() == "")

    pane.open_file(code)
    check("another tab hides the button", not button.get_visible() and not button.get_active())
    pane.open_file(readme)
    check("and coming back finds the preview", button.get_active() and wait_for(preview.get_mapped))

    adjustment = preview.get_vadjustment()
    wait_for(lambda: adjustment.get_upper() > 2000)
    adjustment.set_value(700)
    write(readme, TEXT.replace("# Title", "# Rewritten"))
    check("a change on disk is drawn", wait_for(lambda: "Rewritten" in labels(preview)))
    wait_for(lambda: False, 0.4)
    check("where the reader was", abs(adjustment.get_value() - 700) < 5, adjustment.get_value())

    pane.toggle_search()
    check("a find goes to the source", not opened.previewing and wait_for(opened.view.get_mapped))
    opened.buffer.insert(opened.buffer.get_end_iter(), "\n\nunsaved words")
    button.set_active(True)
    check("the find bar closes", not pane._search_bar.get_search_mode())
    check("unsaved edits are drawn", "unsaved words" in labels(preview))
    pane.open_file(readme, restore_cursor=[4, 0])
    check("a line asked for shows the source", not opened.previewing and not button.get_active())

    button.set_active(True)
    pane._retarget_open(opened.path, opened.path.with_suffix(".txt"))
    check("a rename away from Markdown ends it", not opened.previewing and not button.get_visible())

    # A big document is bounded, and drawn in bounded time.
    row = "- item with `code` and [a link](https://example.com)\n"
    big = mdpreview.MarkdownPreview()
    started = time.monotonic()
    big.show_markdown(row * 6000, True, None)
    took = time.monotonic() - started
    found = labels(big)
    check("a text past the cap says so", "preview stops here" in found[-1], found[-1])
    check("and its widgets are bounded", len(found) < 3 * mdpreview.WIDGET_BUDGET, len(found))
    check(f"in {took:.2f} s", took < 5)
    pane.shutdown()
    print(f"\n{PASSED} passed, {FAILED} failed")
    return 1 if FAILED else 0


def main() -> int:
    root = tempfile.mkdtemp(prefix="collins-editor-preview-")
    try:
        remotefiles.install(e2e_service.harness_link())
        return run(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(_SCRATCH, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
