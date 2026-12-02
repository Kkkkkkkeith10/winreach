"""Screen, mouse, keyboard and windows, through the Windows API (Windows only).

Coordinates are physical screen pixels on the virtual desktop: (0, 0) is the top-left of the
main display, and displays to its left or above have negative coordinates. Screenshots say
how their pixels map to these coordinates.
"""

from __future__ import annotations

import ctypes
import io
import os
import subprocess
import time
from ctypes import wintypes
from dataclasses import dataclass

import psutil


class DesktopError(Exception):
    pass


if os.name != "nt":  # pragma: no cover - the module is only registered on Windows
    raise ImportError("winreach.tools.desktop needs Windows")

user32 = ctypes.WinDLL("user32", use_last_error=True)
shcore = ctypes.WinDLL("shcore")

# Declare handle types so 64-bit window handles are not cut down to 32-bit ints.
_H = wintypes.HWND
for _name, _args, _res in [
    ("GetForegroundWindow", [], _H),
    ("GetWindow", [_H, wintypes.UINT], _H),
    ("IsWindowVisible", [_H], wintypes.BOOL),
    ("IsIconic", [_H], wintypes.BOOL),
    ("GetWindowTextLengthW", [_H], ctypes.c_int),
    ("GetWindowTextW", [_H, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
    ("GetWindowRect", [_H, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
    ("GetWindowThreadProcessId", [_H, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
    ("ShowWindow", [_H, ctypes.c_int], wintypes.BOOL),
    ("SetForegroundWindow", [_H], wintypes.BOOL),
    ("PostMessageW", [_H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
    ("MoveWindow", [_H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL], wintypes.BOOL),
    ("OpenInputDesktop", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
    ("SwitchDesktop", [wintypes.HANDLE], wintypes.BOOL),
    ("CloseDesktop", [wintypes.HANDLE], wintypes.BOOL),
    ("SetCursorPos", [ctypes.c_int, ctypes.c_int], wintypes.BOOL),
]:
    _fn = getattr(user32, _name)
    _fn.argtypes, _fn.restype = _args, _res


def make_dpi_aware() -> None:
    """Use real pixels everywhere, so screenshots and clicks agree on scaled displays."""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
    except (AttributeError, OSError):
        shcore.SetProcessDpiAwareness(2)


# ---------------------------------------------------------------- displays and screenshots

@dataclass
class Display:
    index: int
    name: str
    left: int
    top: int
    right: int
    bottom: int
    primary: bool

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_MonitorEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)


def displays() -> list[Display]:
    found: list[Display] = []

    def callback(hmon, _hdc, _rect, _data):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        r = info.rcMonitor
        found.append(Display(0, info.szDevice, r.left, r.top, r.right, r.bottom, bool(info.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, _MonitorEnumProc(callback), 0)
    found.sort(key=lambda d: (not d.primary, d.left, d.top))
    for i, d in enumerate(found):
        d.index = i
    return found


def screenshot(display: int | None, region: tuple[int, int, int, int] | None, max_width: int) -> tuple[bytes, str]:
    """Capture the screen. Returns JPEG bytes and a note on how to turn image pixels into screen coordinates."""
    from PIL import ImageGrab

    if region:
        left, top, right, bottom = region
    elif display is not None:
        ds = displays()
        if not 0 <= display < len(ds):
            raise DesktopError(f"No display {display}. There are {len(ds)}.")
        d = ds[display]
        left, top, right, bottom = d.left, d.top, d.right, d.bottom
    else:
        ds = displays()
        left, top = min(d.left for d in ds), min(d.top for d in ds)
        right, bottom = max(d.right for d in ds), max(d.bottom for d in ds)
    if right <= left or bottom <= top:
        raise DesktopError("The region is empty.")

    image = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
    scale = 1.0
    if max_width and image.width > max_width:
        scale = image.width / max_width
        image = image.resize((max_width, round(image.height / scale)))
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=80)
    note = (
        f"Captured screen area ({left},{top})-({right},{bottom}), image {image.width}x{image.height}. "
        f"Screen x = {left} + image x * {scale:.4g}; screen y = {top} + image y * {scale:.4g}."
    )
    return buf.getvalue(), note


# ---------------------------------------------------------------- mouse and keyboard input

class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


_INPUT_MOUSE, _INPUT_KEYBOARD = 0, 1
_KEYUP, _UNICODE, _EXTENDED = 0x0002, 0x0004, 0x0001
_WHEEL, _HWHEEL = 0x0800, 0x01000
_BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}


def _send(*inputs: _INPUT) -> None:
    array = (_INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), array, ctypes.sizeof(_INPUT))
    if sent != len(inputs):
        raise DesktopError(
            "Windows blocked the input. This happens when the screen is locked, "
            "or when the window in front belongs to a program running as administrator."
        )


def _mouse(flags: int, data: int = 0) -> _INPUT:
    return _INPUT(type=_INPUT_MOUSE, u=_INPUTUNION(mi=_MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> _INPUT:
    return _INPUT(type=_INPUT_KEYBOARD, u=_INPUTUNION(ki=_KEYBDINPUT(vk, scan, flags, 0, 0)))


def move(x: int, y: int) -> None:
    if not user32.SetCursorPos(int(x), int(y)):
        raise DesktopError(f"Could not move the mouse to ({x}, {y}).")


def cursor() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def click(x: int, y: int, button: str = "left", count: int = 1) -> None:
    if button not in _BUTTONS:
        raise DesktopError(f"button must be one of {', '.join(_BUTTONS)}")
    down, up = _BUTTONS[button]
    move(x, y)
    time.sleep(0.03)
    for i in range(max(1, count)):
        _send(_mouse(down), _mouse(up))
        if i + 1 < count:
            time.sleep(0.06)


def drag(x1: int, y1: int, x2: int, y2: int, button: str = "left", seconds: float = 0.4) -> None:
    down, up = _BUTTONS.get(button, _BUTTONS["left"])
    move(x1, y1)
    time.sleep(0.05)
    _send(_mouse(down))
    steps = max(5, int(seconds * 60))
    for i in range(1, steps + 1):
        move(round(x1 + (x2 - x1) * i / steps), round(y1 + (y2 - y1) * i / steps))
        time.sleep(seconds / steps)
    _send(_mouse(up))


def scroll(x: int, y: int, clicks: int, horizontal: bool = False) -> None:
    move(x, y)
    time.sleep(0.03)
    _send(_mouse(_HWHEEL if horizontal else _WHEEL, 120 * clicks))


_NAMED_KEYS = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10, "ctrl": 0x11,
    "control": 0x11, "alt": 0x12, "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25,
    "up": 0x26, "right": 0x27, "down": 0x28, "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E,
    "del": 0x2E, "win": 0x5B, "windows": 0x5B, "apps": 0x5D, "menu": 0x5D,
    "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE,
}
_NAMED_KEYS.update({f"f{i}": 0x6F + i for i in range(1, 25)})
_EXTENDED_KEYS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D}


def _vk(name: str) -> int:
    n = name.strip().lower()
    if n in _NAMED_KEYS:
        return _NAMED_KEYS[n]
    if len(n) == 1 and (n.isalpha() or n.isdigit()):
        return ord(n.upper())
    if len(n) == 1:
        code = user32.VkKeyScanW(ord(n))
        if code != -1:
            return code & 0xFF
    raise DesktopError(f"Unknown key {name!r}. Use names like ctrl, alt, shift, win, enter, f5, a, 1.")


def press_keys(combo: str, times: int = 1) -> None:
    """Press a key combination such as 'ctrl+s', 'alt+f4', 'win+r' or 'enter'."""
    parts = [p for p in combo.replace(" ", "").split("+") if p] if combo.strip() != "+" else ["plus"]
    vks = [_vk(p) for p in parts]
    for _ in range(max(1, times)):
        downs = [_key(vk, flags=_EXTENDED if vk in _EXTENDED_KEYS else 0) for vk in vks]
        ups = [_key(vk, flags=_KEYUP | (_EXTENDED if vk in _EXTENDED_KEYS else 0)) for vk in reversed(vks)]
        _send(*downs, *ups)
        time.sleep(0.03)


def type_text(text: str) -> None:
    """Type text as if from a keyboard, in any language. Newlines press Enter."""
    for ch in text.replace("\r\n", "\n"):
        if ch == "\n":
            _send(_key(0x0D), _key(0x0D, flags=_KEYUP))
            continue
        units = ch.encode("utf-16-le")
        events = []
        for i in range(0, len(units), 2):
            code = int.from_bytes(units[i : i + 2], "little")
            events += [_key(0, code, _UNICODE), _key(0, code, _UNICODE | _KEYUP)]
        _send(*events)
        time.sleep(0.004)


# ---------------------------------------------------------------- windows and apps

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


@dataclass
class Window:
    handle: int
    title: str
    process: str
    pid: int
    left: int
    top: int
    right: int
    bottom: int
    minimized: bool
    foreground: bool


def windows() -> list[Window]:
    fg = user32.GetForegroundWindow()
    found: list[Window] = []

    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # skip hidden and owned windows
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        cloaked = ctypes.c_int(0)
        ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        if cloaked.value:
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        try:
            pname = psutil.Process(pid.value).name()
        except psutil.Error:
            pname = "?"
        found.append(
            Window(hwnd, buf.value, pname, pid.value, rect.left, rect.top, rect.right, rect.bottom,
                   bool(user32.IsIconic(hwnd)), hwnd == fg)
        )
        return True

    user32.EnumWindows(_EnumWindowsProc(callback), 0)
    return found


def find_window(title: str | None = None, handle: int | None = None) -> Window:
    wins = windows()
    if handle:
        for w in wins:
            if w.handle == handle:
                return w
        raise DesktopError(f"No visible window with handle {handle}.")
    if not title:
        raise DesktopError("Give a window title (or part of one) or a handle.")
    needle = title.lower()
    exact = [w for w in wins if w.title.lower() == needle]
    partial = [w for w in wins if needle in w.title.lower()]
    matches = exact or partial
    if not matches:
        raise DesktopError(f"No window title contains {title!r}. Use list_windows.")
    if len(matches) > 1 and not exact:
        names = "; ".join(f"{w.title!r} ({w.handle})" for w in matches[:8])
        raise DesktopError(f"Several windows match {title!r}: {names}. Be more specific or pass a handle.")
    return matches[0]


def focus(window: Window) -> Window:
    hwnd = window.handle
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows only lets the program that last had input bring a window to the front.
    # A mouse move of zero distance counts as input, which lifts that lock. (Tapping Alt,
    # the usual trick, opens the window's menu bar and swallows the next key typed.)
    _send(_mouse(0x0001))  # MOUSEEVENTF_MOVE by (0, 0)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    if user32.GetForegroundWindow() != hwnd:
        raise DesktopError(f"Windows did not bring {window.title!r} to the front.")
    return find_window(handle=hwnd)


def set_window(window: Window, state: str) -> None:
    codes = {"minimize": 6, "maximize": 3, "restore": 9}
    if state == "close":
        user32.PostMessageW(window.handle, 0x0010, 0, 0)  # WM_CLOSE: the app may ask to save first
        return
    if state not in codes:
        raise DesktopError("state must be minimize, maximize, restore or close")
    user32.ShowWindow(window.handle, codes[state])


def move_window(window: Window, left: int, top: int, width: int, height: int) -> None:
    if not user32.MoveWindow(window.handle, left, top, width, height, True):
        raise DesktopError("Could not move the window.")


def launch(target: str, args: str = "", cwd: str | None = None) -> str:
    """Open a program, file, folder or web address the way the Start menu or Run box would."""
    before = {w.handle for w in windows()}
    ps = (
        "Start-Process -FilePath " + _ps_quote(target)
        + (f" -ArgumentList {_ps_quote(args)}" if args else "")
        + (f" -WorkingDirectory {_ps_quote(cwd)}" if cwd else "")
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True, text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        raise DesktopError(proc.stderr.strip() or f"Could not start {target}.")
    for _ in range(20):
        time.sleep(0.25)
        new = [w for w in windows() if w.handle not in before]
        if new:
            return f"Started {target}. New window: {new[0].title!r} (handle {new[0].handle})."
    return f"Started {target}. No new window appeared within 5 s (it may open later, or reuse a window)."


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def is_locked() -> bool:
    """True when the desktop is locked or on the sign-in screen (input and screenshots won't work)."""
    hdesk = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
    if not hdesk:
        return True
    ok = user32.SwitchDesktop(hdesk)
    user32.CloseDesktop(hdesk)
    return not ok
