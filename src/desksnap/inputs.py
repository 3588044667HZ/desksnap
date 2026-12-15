from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Any

from .errors import ToolError

GLOBAL_INPUT_LOCK = threading.RLock()

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t

# ---- prototypes ---------------------------------------------------------
user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetForegroundWindow.restype = wintypes.HWND
user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
user32.OpenInputDesktop.restype = wintypes.HANDLE
user32.CloseDesktop.argtypes = [wintypes.HANDLE]
user32.CloseDesktop.restype = wintypes.BOOL
user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
user32.GetMonitorInfoW.restype = wintypes.BOOL
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.BringWindowToTop.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.WaitForInputIdle.argtypes = [wintypes.HANDLE, wintypes.DWORD]
user32.WaitForInputIdle.restype = wintypes.DWORD
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ULONG_PTR),
]
user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ScreenToClient.restype = wintypes.BOOL
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
advapi32.OpenProcessToken.restype = wintypes.BOOL
advapi32.GetTokenInformation.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]
advapi32.GetTokenInformation.restype = wintypes.BOOL
advapi32.GetSidSubAuthorityCount.argtypes = [wintypes.LPVOID]
advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
advapi32.GetSidSubAuthority.argtypes = [wintypes.LPVOID, wintypes.DWORD]
advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

SW_RESTORE = 9
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SM_CMONITORS = 80

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUTUNION)]


class InputError(Exception):
    pass


# ---- key table ----------------------------------------------------------
MODIFIER_VK = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "meta": 0x5B,
    "cmd": 0x5B,
    "super": 0x5B,
}

NAMED_VK: dict[str, tuple[int, bool]] = {
    "enter": (0x0D, False),
    "return": (0x0D, False),
    "tab": (0x09, False),
    "esc": (0x1B, False),
    "escape": (0x1B, False),
    "space": (0x20, False),
    "backspace": (0x08, False),
    "back": (0x08, False),
    "delete": (0x2E, True),
    "del": (0x2E, True),
    "insert": (0x2D, True),
    "ins": (0x2D, True),
    "home": (0x24, True),
    "end": (0x23, True),
    "pageup": (0x21, True),
    "pgup": (0x21, True),
    "pagedown": (0x22, True),
    "pgdn": (0x22, True),
    "up": (0x26, True),
    "arrowup": (0x26, True),
    "down": (0x28, True),
    "arrowdown": (0x28, True),
    "left": (0x25, True),
    "arrowleft": (0x25, True),
    "right": (0x27, True),
    "arrowright": (0x27, True),
    "printscreen": (0x2C, True),
    "prtsc": (0x2C, True),
    "pause": (0x13, False),
    "capslock": (0x14, False),
    "numlock": (0x90, True),
    "scrolllock": (0x91, False),
    "apps": (0x5D, True),
    "multiply": (0x6A, False),
    "add": (0x6B, False),
    "subtract": (0x6D, False),
    "decimal": (0x6E, False),
    "divide": (0x6F, True),
}
for _i in range(1, 25):
    NAMED_VK[f"f{_i}"] = (0x6F + _i, False)


def _send_inputs(items: list[INPUT]) -> None:
    if not items:
        return
    size = ctypes.sizeof(INPUT)
    array = (INPUT * len(items))(*items)
    sent = user32.SendInput(len(items), ctypes.cast(array, ctypes.c_void_p), size)
    if sent != len(items):
        err = ctypes.get_last_error()
        raise InputError(f"SendInput 仅发送 {sent}/{len(items)} 个事件（error={err}）")


def _key_input(vk: int) -> INPUT:
    item = INPUT()
    item.type = INPUT_KEYBOARD
    item.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
    return item


def _key_input_ex(vk: int, flags: int) -> INPUT:
    item = INPUT()
    item.type = INPUT_KEYBOARD
    item.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
    return item


def _unicode_input(unit: int, flags: int) -> INPUT:
    item = INPUT()
    item.type = INPUT_KEYBOARD
    item.union.ki = KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE | flags, time=0, dwExtraInfo=0)
    return item


def _mouse_input(dx: int, dy: int, data: int, flags: int) -> INPUT:
    item = INPUT()
    item.type = INPUT_MOUSE
    item.union.mi = MOUSEINPUT(
        dx=dx,
        dy=dy,
        mouseData=ctypes.c_ulong(data & 0xFFFFFFFF).value,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return item


def parse_chord(keys: str) -> tuple[list[tuple[int, bool]], list[tuple[int, bool]]]:
    """Return (modifiers, main_keys) as (vk, extended) pairs."""
    if not isinstance(keys, str) or not keys.strip():
        raise ToolError("invalid_argument", "keys 不能为空", hint="例如 Enter、Tab、Ctrl+S")
    raw = keys.strip()
    if "+" in raw:
        tokens = [part.strip() for part in raw.split("+")]
    else:
        tokens = [raw]
    if any(not token for token in tokens):
        raise ToolError(
            "invalid_argument", f"无法解析按键组合：{keys!r}", hint="例如 Ctrl+S、Alt+F4、Shift+Tab"
        )
    modifiers: list[tuple[int, bool]] = []
    mains: list[tuple[int, bool]] = []
    for token in tokens:
        lowered = token.casefold()
        if lowered in MODIFIER_VK and len(tokens) > 1:
            modifiers.append((MODIFIER_VK[lowered], lowered in ("win", "meta", "cmd", "super")))
            continue
        if lowered in NAMED_VK:
            mains.append(NAMED_VK[lowered])
            continue
        if len(token) == 1:
            ch = token.upper()
            code = ord(ch)
            if 0x30 <= code <= 0x5A or 0x41 <= code <= 0x5A:
                mains.append((code, False))
                continue
        raise ToolError(
            "invalid_argument",
            f"无法识别的按键：{token!r}",
            hint="支持单个字符、Enter/Tab/Esc/F1-F24/方向键等，或 Ctrl+S 组合",
        )
    if len(mains) != 1:
        raise ToolError(
            "invalid_argument",
            f"按键组合必须且只能包含一个主键：{keys!r}",
            hint="例如 Ctrl+S、Alt+F4；带修饰键时用 + 连接",
        )
    if len(modifiers) > 4 or len({vk for vk, _ in modifiers}) != len(modifiers):
        raise ToolError("invalid_argument", f"修饰键过多或重复：{keys!r}")
    return modifiers, mains


def send_chord(keys: str) -> None:
    modifiers, mains = parse_chord(keys)
    items: list[INPUT] = []
    for vk, extended in modifiers:
        flags = KEYEVENTF_EXTENDEDKEY if extended else 0
        items.append(_key_input_ex(vk, flags))
    vk, extended = mains[0]
    flags = KEYEVENTF_EXTENDEDKEY if extended else 0
    items.append(_key_input_ex(vk, flags))
    items.append(_key_input_ex(vk, flags | KEYEVENTF_KEYUP))
    for mod_vk, mod_ext in reversed(modifiers):
        mod_flags = (KEYEVENTF_EXTENDEDKEY if mod_ext else 0) | KEYEVENTF_KEYUP
        items.append(_key_input_ex(mod_vk, mod_flags))
    with GLOBAL_INPUT_LOCK:
        _send_inputs(items)


def type_unicode(text: str) -> None:
    if not isinstance(text, str):
        raise ToolError("invalid_argument", "text 必须是字符串")
    if len(text) > 10000:
        raise ToolError("invalid_argument", "text 过长（最多 10000 字符）")
    if not text:
        return
    items: list[INPUT] = []
    for ch in text:
        if ch in ("\n", "\r"):
            items.append(_key_input(0x0D))
            items.append(_key_input_ex(0x0D, KEYEVENTF_KEYUP))
            continue
        if ch == "\t":
            items.append(_key_input(0x09))
            items.append(_key_input_ex(0x09, KEYEVENTF_KEYUP))
            continue
        data = ch.encode("utf-16-le")
        for offset in range(0, len(data), 2):
            unit = int.from_bytes(data[offset : offset + 2], "little")
            items.append(_unicode_input(unit, 0))
            items.append(_unicode_input(unit, KEYEVENTF_KEYUP))
    with GLOBAL_INPUT_LOCK:
        chunk_size = 64
        for start in range(0, len(items), chunk_size):
            _send_inputs(items[start : start + chunk_size])
            time.sleep(0.005)


def _virtual_screen() -> tuple[int, int, int, int]:
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if vw <= 0:
        vw = 1
    if vh <= 0:
        vh = 1
    return vx, vy, vw, vh


def _normalize_point(x: int, y: int) -> tuple[int, int]:
    vx, vy, vw, vh = _virtual_screen()
    nx = int((x - vx) * 65535 / max(1, vw - 1))
    ny = int((y - vy) * 65535 / max(1, vh - 1))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def move_pointer(x: int, y: int) -> None:
    nx, ny = _normalize_point(x, y)
    with GLOBAL_INPUT_LOCK:
        _send_inputs(
            [_mouse_input(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)]
        )


def click_pointer(x: int, y: int, button: str = "left", count: int = 1) -> None:
    flags_map = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }
    if button not in flags_map:
        raise ToolError("invalid_argument", f"不支持的鼠标键：{button}", hint="left / right / middle")
    if not isinstance(count, int) or isinstance(count, bool) or count not in (1, 2):
        raise ToolError("invalid_argument", "count 必须是 1 或 2", hint="1=单击，2=双击")
    down, up = flags_map[button]
    nx, ny = _normalize_point(x, y)
    with GLOBAL_INPUT_LOCK:
        _send_inputs(
            [_mouse_input(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)]
        )
        for index in range(count):
            _send_inputs([_mouse_input(0, 0, 0, down)])
            time.sleep(0.02)
            _send_inputs([_mouse_input(0, 0, 0, up)])
            if index + 1 < count:
                time.sleep(0.06)


def wheel_pointer(x: int, y: int, direction: str, amount: int = 600) -> None:
    if direction not in ("up", "down", "left", "right"):
        raise ToolError("invalid_argument", f"不支持的滚动方向：{direction}", hint="up / down / left / right")
    try:
        pixels = int(amount)
    except (TypeError, ValueError) as exc:
        raise ToolError("invalid_argument", "amount 必须是整数像素") from exc
    if pixels <= 0 or pixels > 24000:
        raise ToolError("invalid_argument", "amount 必须在 1..24000 之间")
    notches = max(1, min(20, round(pixels / 100)))
    nx, ny = _normalize_point(x, y)
    with GLOBAL_INPUT_LOCK:
        _send_inputs(
            [_mouse_input(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)]
        )
        for _ in range(notches):
            if direction == "up":
                _send_inputs([_mouse_input(0, 0, 120, MOUSEEVENTF_WHEEL)])
            elif direction == "down":
                _send_inputs([_mouse_input(0, 0, -120, MOUSEEVENTF_WHEEL)])
            elif direction == "right":
                _send_inputs([_mouse_input(0, 0, 120, MOUSEEVENTF_HWHEEL)])
            else:
                _send_inputs([_mouse_input(0, 0, -120, MOUSEEVENTF_HWHEEL)])
            time.sleep(0.02)


# ---- window-message fallbacks (headless / disconnected session) ---------
SMTO_ABORTIFHUNG = 0x0002
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_RBUTTONDBLCLK = 0x0206
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MBUTTONDBLCLK = 0x0209
WM_MOUSEWHEEL = 0x020A
WM_MOUSEHWHEEL = 0x020E
BM_CLICK = 0x00F5
EM_SETSEL = 0x00B1
EM_REPLACESEL = 0x00C2


def _lparam_xy(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _screen_to_client(hwnd: int, x: int, y: int) -> tuple[int, int]:
    point = wintypes.POINT(int(x), int(y))
    if not user32.ScreenToClient(hwnd, ctypes.byref(point)):
        return int(x), int(y)
    return int(point.x), int(point.y)


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def window_at_point(x: int, y: int) -> int:
    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    return int(hwnd or 0)


def _post(hwnd: int, msg: int, wparam: int, lparam: int) -> None:
    if not user32.PostMessageW(hwnd, msg, wparam, lparam):
        err = ctypes.get_last_error()
        raise InputError(f"PostMessage 失败（msg=0x{msg:04X}, error={err}）")


def _send_timeout(hwnd: int, msg: int, wparam: int, lparam: int, timeout_ms: int = 1000) -> int:
    result = ULONG_PTR()
    ok = user32.SendMessageTimeoutW(
        hwnd, msg, wparam, lparam, SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result)
    )
    if not ok:
        return 0
    return int(result.value)


def post_click_hwnd(
    hwnd: int,
    screen_x: int,
    screen_y: int,
    button: str = "left",
    count: int = 1,
    class_name: str = "",
) -> None:
    """Post mouse-click messages directly to hwnd (no foreground / SendInput needed)."""
    if not hwnd:
        raise InputError("无效控件窗口句柄")
    if button not in ("left", "right", "middle"):
        raise ToolError("invalid_argument", f"不支持的鼠标键：{button}")
    if count not in (1, 2):
        raise ToolError("invalid_argument", "count 必须是 1 或 2")
    cls = class_name or _class_name(hwnd)
    if button == "left" and count == 1 and "button" in cls.casefold():
        _post(hwnd, BM_CLICK, 0, 0)
        return
    flags = {
        "left": (WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK, 0x0001),
        "right": (WM_RBUTTONDOWN, WM_RBUTTONUP, WM_RBUTTONDBLCLK, 0x0002),
        "middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, WM_MBUTTONDBLCLK, 0x0010),
    }[button]
    down, up, dbl, mk = flags
    cx, cy = _screen_to_client(hwnd, screen_x, screen_y)
    lparam = _lparam_xy(cx, cy)
    _post(hwnd, WM_MOUSEMOVE, 0, lparam)
    for index in range(count):
        if index == 1:
            _post(hwnd, dbl, mk, lparam)
            _post(hwnd, up, 0, lparam)
        else:
            _post(hwnd, down, mk, lparam)
            _post(hwnd, up, 0, lparam)


def _key_lparam(scan: int, extended: bool, up: bool) -> int:
    lparam = 1 | ((scan & 0xFF) << 16)
    if extended:
        lparam |= 1 << 24
    if up:
        lparam |= (1 << 30) | (1 << 31)
    return lparam


def post_chord_hwnd(hwnd: int, keys: str) -> None:
    """Post WM_KEYDOWN/WM_KEYUP for a key chord to hwnd (best effort without foreground)."""
    if not hwnd:
        raise InputError("无效控件窗口句柄")
    modifiers, mains = parse_chord(keys)
    main_vk, main_ext = mains[0]

    def _scan(vk: int) -> int:
        return int(user32.MapVirtualKeyW(vk, 0) or 0)

    items: list[tuple[int, int, int]] = []
    for vk, extended in modifiers:
        items.append((WM_KEYDOWN, vk, _key_lparam(_scan(vk), extended, False)))
    items.append((WM_KEYDOWN, main_vk, _key_lparam(_scan(main_vk), main_ext, False)))
    items.append((WM_KEYUP, main_vk, _key_lparam(_scan(main_vk), main_ext, True)))
    for vk, extended in reversed(modifiers):
        items.append((WM_KEYUP, vk, _key_lparam(_scan(vk), extended, True)))
    for msg, vk, lparam in items:
        _post(hwnd, msg, vk, lparam)


def get_text_hwnd(hwnd: int) -> str | None:
    if not hwnd:
        return None
    length = _send_timeout(hwnd, WM_GETTEXTLENGTH, 0, 0)
    if length <= 0:
        # empty text or non-text control; verify with a tiny buffer
        length = 0
    buffer = ctypes.create_unicode_buffer(max(1, min(length, 200000)) + 1)
    copied = _send_timeout(hwnd, WM_GETTEXT, len(buffer), ctypes.addressof(buffer))
    if copied <= 0 and length > 0:
        return None
    return buffer.value


def set_text_hwnd(hwnd: int, text: str) -> bool:
    """Replace the whole text of a classic edit-like control via window messages."""
    if not hwnd:
        return False
    buffer = ctypes.create_unicode_buffer(str(text))
    result = _send_timeout(hwnd, WM_SETTEXT, 0, ctypes.addressof(buffer))
    if result:
        return True
    _send_timeout(hwnd, EM_SETSEL, 0, -1)
    result = _send_timeout(hwnd, EM_REPLACESEL, 1, ctypes.addressof(buffer))
    return bool(result)


def _caret_to_end(hwnd: int, length: int) -> None:
    # Move caret to the end so subsequent posted WM_KEYDOWN/WM_CHAR continues after appended text.
    _send_timeout(hwnd, EM_SETSEL, max(0, int(length)), max(0, int(length)))


def append_text_hwnd(hwnd: int, text: str) -> bool:
    """Append text to a classic edit-like control (headless substitute for typing at caret end)."""
    if not hwnd:
        return False
    current = get_text_hwnd(hwnd)
    if current is None:
        current = ""
    combined = current + str(text)
    ok = set_text_hwnd(hwnd, combined)
    if ok:
        _caret_to_end(hwnd, len(combined))
    return ok


def post_wheel_hwnd(
    hwnd: int, screen_x: int, screen_y: int, direction: str, amount: int = 600
) -> None:
    if not hwnd:
        raise InputError("无效控件窗口句柄")
    if direction not in ("up", "down", "left", "right"):
        raise ToolError("invalid_argument", f"不支持的滚动方向：{direction}", hint="up / down / left / right")
    try:
        pixels = int(amount)
    except (TypeError, ValueError) as exc:
        raise ToolError("invalid_argument", "amount 必须是整数像素") from exc
    if pixels <= 0 or pixels > 24000:
        raise ToolError("invalid_argument", "amount 必须在 1..24000 之间")
    notches = max(1, min(20, round(pixels / 100)))
    delta = 120 * notches
    if direction == "up":
        msg, signed = WM_MOUSEWHEEL, delta
    elif direction == "down":
        msg, signed = WM_MOUSEWHEEL, -delta
    elif direction == "right":
        msg, signed = WM_MOUSEHWHEEL, delta
    else:
        msg, signed = WM_MOUSEHWHEEL, -delta
    wparam = (signed & 0xFFFF) << 16
    lparam = _lparam_xy(screen_x, screen_y)
    _post(hwnd, msg, wparam, lparam)


def post_mouse_move_hwnd(hwnd: int, screen_x: int, screen_y: int) -> None:
    if not hwnd:
        raise InputError("无效控件窗口句柄")
    cx, cy = _screen_to_client(hwnd, screen_x, screen_y)
    _post(hwnd, WM_MOUSEMOVE, 0, _lparam_xy(cx, cy))


# ---- focus / desktop state ---------------------------------------------
def _window_thread_id(hwnd: int) -> int:
    if not hwnd:
        return 0
    return int(user32.GetWindowThreadProcessId(hwnd, None))


def force_foreground(hwnd: int) -> bool:
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    with GLOBAL_INPUT_LOCK:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        if user32.GetForegroundWindow() == hwnd:
            return True
        current_tid = int(kernel32.GetCurrentThreadId())
        fg = int(user32.GetForegroundWindow() or 0)
        fg_tid = _window_thread_id(fg)
        target_tid = _window_thread_id(hwnd)
        attached: list[int] = []
        for tid in (fg_tid, target_tid):
            if tid and tid != current_tid and tid not in attached:
                if user32.AttachThreadInput(current_tid, tid, True):
                    attached.append(tid)
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            for tid in reversed(attached):
                user32.AttachThreadInput(current_tid, tid, False)
        for _ in range(15):
            if user32.GetForegroundWindow() == hwnd:
                return True
            time.sleep(0.04)
        return user32.GetForegroundWindow() == hwnd


def wait_input_idle(hwnd: int, timeout_ms: int = 1000) -> bool:
    if not hwnd:
        return False
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return False
    handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | SYNCHRONIZE, False, pid.value)
    if not handle:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid.value)
    if not handle:
        return False
    try:
        result = user32.WaitForInputIdle(handle, max(0, int(timeout_ms)))
        return result == 0
    finally:
        kernel32.CloseHandle(handle)


def desktop_state() -> dict[str, Any]:
    """Check whether an interactive input desktop is reachable."""
    hdesk = user32.OpenInputDesktop(0, False, 0x0001)
    if not hdesk:
        err = ctypes.get_last_error()
        return {
            "interactive": False,
            "reason": f"OpenInputDesktop 失败（error={err}，会话可能已断开或锁定）",
        }
    try:
        name_buf = ctypes.create_unicode_buffer(128)
        needed = wintypes.DWORD()
        name = ""
        user32.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        if user32.GetUserObjectInformationW(hdesk, 2, name_buf, 256, ctypes.byref(needed)):
            name = name_buf.value
        fg = int(user32.GetForegroundWindow() or 0)
        if name and name.casefold() != "default":
            return {
                "interactive": False,
                "reason": f"当前输入桌面不是 Default（{name}），可能处于锁屏/UAC",
                "input_desktop": name,
            }
        if fg == 0:
            return {
                "interactive": False,
                "reason": "没有前台窗口（会话可能已断开或锁定）",
                "input_desktop": name,
            }
        return {"interactive": True, "reason": "", "input_desktop": name, "foreground": fg}
    finally:
        user32.CloseDesktop(hdesk)


# ---- integrity / elevation ----------------------------------------------
def _token_integrity(process_handle: int) -> int | None:
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(process_handle, TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
        if size.value == 0:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(
            token, TOKEN_INTEGRITY_LEVEL, buffer, size.value, ctypes.byref(size)
        ):
            return None
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        if not sid:
            return None
        count_ptr = advapi32.GetSidSubAuthorityCount(sid)
        if not count_ptr:
            return None
        count = count_ptr[0]
        if count == 0:
            return None
        rid_ptr = advapi32.GetSidSubAuthority(sid, count - 1)
        if not rid_ptr:
            return None
        return int(rid_ptr[0])
    finally:
        kernel32.CloseHandle(token)


def process_integrity(pid: int) -> int | None:
    if not pid:
        return None
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        return _token_integrity(handle)
    finally:
        kernel32.CloseHandle(handle)


def own_integrity() -> int | None:
    return _token_integrity(kernel32.GetCurrentProcess())


def is_elevated() -> bool:
    level = own_integrity()
    return level is not None and level >= 0x3000


def is_target_elevated(pid: int, own_level: int | None = None) -> bool:
    target = process_integrity(pid)
    base = own_level if own_level is not None else own_integrity()
    if target is None or base is None:
        return False
    return target > base


# ---- DPI / monitors ------------------------------------------------------
_dpi_state: str = "unset"


def enable_dpi_awareness() -> str:
    global _dpi_state
    if _dpi_state != "unset":
        return _dpi_state
    try:
        fn = user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        if fn(ctypes.c_void_p(-4)):
            _dpi_state = "per_monitor_v2"
            return _dpi_state
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore")
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if shcore.SetProcessDpiAwareness(2) == 0:
            _dpi_state = "per_monitor_v1"
            return _dpi_state
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware.restype = wintypes.BOOL
        if user32.SetProcessDPIAware():
            _dpi_state = "system_aware"
            return _dpi_state
    except Exception:
        pass
    _dpi_state = "unaware"
    return _dpi_state


def dpi_state() -> str:
    return _dpi_state


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


def list_monitors() -> list[dict[str, Any]]:
    monitors: list[dict[str, Any]] = []
    MonitorEnumProc = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
    )
    shcore = None
    try:
        shcore = ctypes.WinDLL("shcore")
        shcore.GetDpiForMonitor.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.POINTER(wintypes.UINT),
            ctypes.POINTER(wintypes.UINT),
        ]
        shcore.GetDpiForMonitor.restype = ctypes.c_long
    except Exception:
        shcore = None

    def _callback(hmon, hdc, rect, lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            width = int(info.rcMonitor.right - info.rcMonitor.left)
            height = int(info.rcMonitor.bottom - info.rcMonitor.top)
            dpi = 96
            if shcore is not None:
                dx = wintypes.UINT()
                dy = wintypes.UINT()
                try:
                    if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value:
                        dpi = int(dx.value)
                except Exception:
                    pass
            monitors.append(
                {
                    "primary": bool(info.dwFlags & 1),
                    "width": width,
                    "height": height,
                    "dpi": dpi,
                }
            )
        return True

    try:
        user32.EnumDisplayMonitors.argtypes = [
            wintypes.HDC,
            ctypes.c_void_p,
            MonitorEnumProc,
            wintypes.LPARAM,
        ]
        user32.EnumDisplayMonitors.restype = wintypes.BOOL
        user32.EnumDisplayMonitors(None, None, MonitorEnumProc(_callback), 0)
    except Exception:
        pass
    if not monitors:
        monitors.append(
            {
                "primary": True,
                "width": int(user32.GetSystemMetrics(0)),
                "height": int(user32.GetSystemMetrics(1)),
                "dpi": 96,
            }
        )
    return monitors
