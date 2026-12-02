"""Desktop tools against a real Windows desktop.

These move the mouse and type, so they only run when asked:
    set WINREACH_DESKTOP_TESTS=1 && pytest tests/test_desktop_windows.py
Run them on an unlocked PC that nobody is using at the time. They open and close Notepad.
"""

import io
import os
import subprocess
import time

import pytest

pytestmark = pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("WINREACH_DESKTOP_TESTS"),
    reason="needs Windows and WINREACH_DESKTOP_TESTS=1",
)

if os.name == "nt":
    from winreach.tools import desktop


def clipboard() -> str:
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                          "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw"],
                         capture_output=True, timeout=20)
    return out.stdout.decode("utf-8", errors="replace").rstrip("\r\n")


@pytest.fixture(scope="module", autouse=True)
def dpi():
    desktop.make_dpi_aware()


@pytest.fixture
def notepad():
    proc = subprocess.Popen(["notepad.exe"])
    win = None
    for _ in range(40):
        time.sleep(0.25)
        mine = [w for w in desktop.windows() if w.pid == proc.pid]
        if mine:
            win = mine[0]
            break
    if win is None:  # newer Windows starts Notepad under a different process
        win = desktop.find_window("Untitled - Notepad")
    desktop.move_window(win, 100, 100, 900, 600)
    win = desktop.focus(win)
    yield win
    subprocess.run(["taskkill", "/F", "/PID", str(win.pid)], capture_output=True)


def select_all_copy() -> str:
    desktop.press_keys("ctrl+a")
    desktop.press_keys("ctrl+c")
    time.sleep(0.3)
    return clipboard()


def test_not_locked():
    assert not desktop.is_locked()


def test_displays_and_screenshots():
    ds = desktop.displays()
    assert ds and ds[0].primary and ds[0].width > 0
    from PIL import Image

    data, note = desktop.screenshot(None, None, 1000)
    assert Image.open(io.BytesIO(data)).width == 1000 and "Screen x" in note
    data, _ = desktop.screenshot(0, None, 0)
    assert Image.open(io.BytesIO(data)).size == (ds[0].width, ds[0].height)
    data, note = desktop.screenshot(None, (10, 20, 210, 120), 1600)
    assert Image.open(io.BytesIO(data)).size == (200, 100) and "(10,20)" in note
    with pytest.raises(desktop.DesktopError):
        desktop.screenshot(len(ds), None, 1000)


def test_move_mouse():
    desktop.move(300, 250)
    assert desktop.cursor() == (300, 250)


def test_type_any_language_and_newlines(notepad):
    text = "Hello winreach 1+1=2\nsecond line 中文 測試 ✓ é 😀"
    desktop.type_text(text)
    assert select_all_copy() == text.replace("\n", "\r\n")


def test_click_places_the_caret(notepad):
    desktop.type_text("abc")
    desktop.click(notepad.left + 400, notepad.top + 400)  # empty area below the text: caret to the end
    desktop.type_text("X")
    assert select_all_copy() == "abcX"


def test_double_click_and_drag_select(notepad):
    desktop.type_text("first second third")
    shot, note = desktop.screenshot(None, (notepad.left, notepad.top, notepad.right, notepad.bottom), 0)
    # Drag from far right of the line back to its start selects the whole line.
    y = _first_text_row(shot) + notepad.top
    desktop.drag(notepad.left + 600, y, notepad.left + 5, y)
    desktop.press_keys("ctrl+c")
    time.sleep(0.3)
    assert clipboard() == "first second third"


def _first_text_row(jpeg: bytes) -> int:
    """y of the first row with dark pixels below the menu bar (the typed text)."""
    from PIL import Image

    img = Image.open(io.BytesIO(jpeg)).convert("L")
    for y in range(60, img.height):
        if any(img.getpixel((x, y)) < 100 for x in range(20, 300, 2)):
            return y + 3
    raise AssertionError("no text found")


def test_scroll_and_keys(notepad):
    desktop.type_text("\n".join(f"line {i}" for i in range(200)))
    desktop.press_keys("ctrl+home")
    desktop.scroll(notepad.left + 400, notepad.top + 300, -10)
    desktop.press_keys("ctrl+end")
    desktop.press_keys("shift+home")
    desktop.press_keys("ctrl+c")
    time.sleep(0.3)
    assert clipboard() == "line 199"


def test_window_states_and_focus(notepad):
    desktop.set_window(notepad, "minimize")
    time.sleep(0.3)
    assert desktop.find_window(handle=notepad.handle).minimized
    w = desktop.focus(desktop.find_window(handle=notepad.handle))
    assert w.foreground and not w.minimized
    desktop.move_window(w, 150, 160, 700, 500)
    w = desktop.find_window(handle=notepad.handle)
    assert (w.left, w.top, w.right - w.left, w.bottom - w.top) == (150, 160, 700, 500)


def test_find_window_errors():
    with pytest.raises(desktop.DesktopError):
        desktop.find_window("no window has this title 123")
    with pytest.raises(desktop.DesktopError):
        desktop.find_window(None, None)


def test_unknown_key():
    with pytest.raises(desktop.DesktopError):
        desktop.press_keys("ctrl+notakey")


def test_launch_app():
    msg = desktop.launch("notepad")
    assert "New window" in msg
    handle = int(msg.rsplit("handle ", 1)[1].rstrip(")."))
    subprocess.run(["taskkill", "/F", "/PID", str(desktop.find_window(handle=handle).pid)], capture_output=True)
