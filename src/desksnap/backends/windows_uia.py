from __future__ import annotations

import ctypes
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from typing import Any

from .. import inputs
from ..errors import ToolError
from .base import (
    ElementDescriptor,
    ElementState,
    InvokeJob,
    RawNode,
    Rect,
    TreeSnapshot,
    WindowInfo,
)

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi")
except OSError:  # pragma: no cover - only on unusual Windows installs
    dwmapi = None

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
GW_OWNER = 4
DWMWA_CLOAKED = 14
MONITOR_DEFAULTTONULL = 0

user32.EnumWindows.argtypes = [
    ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
    wintypes.LPARAM,
]
user32.EnumWindows.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsWindowEnabled.argtypes = [wintypes.HWND]
user32.IsWindowEnabled.restype = wintypes.BOOL
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = wintypes.HWND

SYSTEM_CLASSES = {
    "Progman",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "WorkerW",
    "DV2ControlHost",
    "MsgrIMEWindowClass",
    "SysShadow",
}
DIALOG_CLASSES = {"#32770", "TaskDialog", "TaskDialogIndirect"}
WIN32_RISKY_CLASSES = {
    "Button",
    "ComboBox",
    "ComboBoxEx32",
    "ListBox",
    "SysListView32",
    "SysTreeView32",
    "MenuItem",
    "ToolbarWindow32",
    "#32770",
}

CONTROL_TYPE_MAP: dict[int, str] = {
    50000: "button",
    50001: "calendar",
    50002: "checkbox",
    50003: "combobox",
    50004: "edit",
    50005: "hyperlink",
    50006: "image",
    50007: "listitem",
    50008: "list",
    50009: "menu",
    50010: "menubar",
    50011: "menuitem",
    50012: "progressbar",
    50013: "radiobutton",
    50014: "scrollbar",
    50015: "slider",
    50016: "spinner",
    50017: "statusbar",
    50018: "tab",
    50019: "tabitem",
    50020: "text",
    50021: "toolbar",
    50022: "tooltip",
    50023: "tree",
    50024: "treeitem",
    50025: "custom",
    50026: "group",
    50027: "thumb",
    50028: "datagrid",
    50029: "dataitem",
    50030: "document",
    50031: "splitbutton",
    50032: "window",
    50033: "pane",
    50034: "header",
    50035: "headeritem",
    50036: "table",
    50037: "titlebar",
    50038: "separator",
    50039: "semanticzoom",
    50040: "appbar",
    50041: "dialog",
}

PATTERN_PROPERTIES = (
    ("invoke", "UIA_IsInvokePatternAvailablePropertyId"),
    ("value", "UIA_IsValuePatternAvailablePropertyId"),
    ("toggle", "UIA_IsTogglePatternAvailablePropertyId"),
    ("selectionitem", "UIA_IsSelectionItemPatternAvailablePropertyId"),
    ("expandcollapse", "UIA_IsExpandCollapsePatternAvailablePropertyId"),
    ("rangevalue", "UIA_IsRangeValuePatternAvailablePropertyId"),
    ("scroll", "UIA_IsScrollPatternAvailablePropertyId"),
    ("scrollitem", "UIA_IsScrollItemPatternAvailablePropertyId"),
    ("text", "UIA_IsTextPatternAvailablePropertyId"),
    ("legacy", "UIA_IsLegacyIAccessiblePatternAvailablePropertyId"),
    ("selection", "UIA_IsSelectionPatternAvailablePropertyId"),
    ("window", "UIA_IsWindowPatternAvailablePropertyId"),
)

CACHED_PROPERTY_NAMES = (
    "UIA_ControlTypePropertyId",
    "UIA_NamePropertyId",
    "UIA_AutomationIdPropertyId",
    "UIA_ClassNamePropertyId",
    "UIA_FrameworkIdPropertyId",
    "UIA_ProcessIdPropertyId",
    "UIA_NativeWindowHandlePropertyId",
    "UIA_ValueValuePropertyId",
    "UIA_ValueIsReadOnlyPropertyId",
    "UIA_ToggleToggleStatePropertyId",
    "UIA_SelectionItemIsSelectedPropertyId",
    "UIA_ExpandCollapseExpandCollapseStatePropertyId",
    "UIA_IsEnabledPropertyId",
    "UIA_IsOffscreenPropertyId",
    "UIA_HasKeyboardFocusPropertyId",
    "UIA_IsPasswordPropertyId",
    "UIA_BoundingRectanglePropertyId",
    "UIA_HelpTextPropertyId",
    "UIA_FullDescriptionPropertyId",
    "UIA_ItemStatusPropertyId",
    "UIA_IsRequiredForFormPropertyId",
    "UIA_IsDataValidForFormPropertyId",
    "UIA_LiveSettingPropertyId",
    "UIA_IsDialogPropertyId",
    "UIA_IsInvokePatternAvailablePropertyId",
    "UIA_IsValuePatternAvailablePropertyId",
    "UIA_IsTogglePatternAvailablePropertyId",
    "UIA_IsSelectionItemPatternAvailablePropertyId",
    "UIA_IsExpandCollapsePatternAvailablePropertyId",
    "UIA_IsRangeValuePatternAvailablePropertyId",
    "UIA_IsScrollPatternAvailablePropertyId",
    "UIA_IsScrollItemPatternAvailablePropertyId",
    "UIA_IsTextPatternAvailablePropertyId",
    "UIA_IsLegacyIAccessiblePatternAvailablePropertyId",
    "UIA_IsSelectionPatternAvailablePropertyId",
    "UIA_IsWindowPatternAvailablePropertyId",
)


# ---- COM / UIA module loading ------------------------------------------
_UIA_LOCK = threading.Lock()
_UIA_MODULE: Any = None
_UIA_LOAD_ERROR: str | None = None


def init_thread_com() -> tuple[bool, str | None]:
    try:
        import comtypes

        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            return True, None
        except OSError as exc:
            # RPC_E_CHANGED_MODE (-2147417850): already initialized on this thread
            if getattr(exc, "winerror", None) == -2147417850 or "-2147417850" in str(exc):
                return False, None
            return False, None
    except Exception as exc:  # pragma: no cover
        return False, f"{type(exc).__name__}: {exc}"


def load_uia_module() -> Any:
    global _UIA_MODULE, _UIA_LOAD_ERROR
    with _UIA_LOCK:
        if _UIA_MODULE is not None:
            return _UIA_MODULE
        if _UIA_LOAD_ERROR is not None:
            raise RuntimeError(_UIA_LOAD_ERROR)
        try:
            import comtypes.client

            comtypes.client.GetModule("UIAutomationCore.dll")
            import comtypes.gen.UIAutomationClient as UIA  # type: ignore

            _UIA_MODULE = UIA
            return UIA
        except Exception as exc:  # pragma: no cover - depends on Windows install
            _UIA_LOAD_ERROR = f"{type(exc).__name__}: {exc}"
            raise RuntimeError(_UIA_LOAD_ERROR) from exc


def _parse_rect_value(value: Any) -> Rect | None:
    if value is None:
        return None
    if hasattr(value, "right") and hasattr(value, "bottom"):
        left = float(value.left)
        top = float(value.top)
        width = float(value.right) - left
        height = float(value.bottom) - top
        return Rect(int(round(left)), int(round(top)), int(round(width)), int(round(height)))
    if hasattr(value, "width") and hasattr(value, "height") and hasattr(value, "x"):
        return Rect(int(round(value.x)), int(round(value.y)), int(round(value.width)), int(round(value.height)))
    if isinstance(value, (tuple, list)) and len(value) == 4:
        left, top, width, height = (float(item) for item in value)
        return Rect(int(round(left)), int(round(top)), int(round(width)), int(round(height)))
    return None


def _map_toggle_state(value: Any) -> str | None:
    return {0: "off", 1: "on", 2: "indeterminate"}.get(value)


def _map_expand_state(value: Any) -> str | None:
    return {0: "collapsed", 1: "expanded", 2: "partially", 3: "leaf"}.get(value)


# ---- Win32 window enumeration -------------------------------------------
def _text_of(hwnd: int) -> str:
    length = int(user32.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _class_of(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _is_cloaked(hwnd: int) -> bool:
    if dwmapi is None:
        return False
    try:
        value = wintypes.DWORD()
        hr = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
        return hr == 0 and value.value != 0
    except Exception:
        return False


class WindowsUiaBackend:
    def __init__(self, input_mode: str = "auto") -> None:
        self._input_mode = (input_mode or "auto").strip().lower()
        if self._input_mode not in ("auto", "message", "sendinput"):
            self._input_mode = "auto"
        self._com_owned, _ = init_thread_com()
        self._uia: Any = None
        self._UIA: Any = None
        self._cache: Any = None
        self._true_cond: Any = None
        self._init_error: str | None = None
        self._own_level = inputs.own_integrity()
        self._proc_cache: dict[int, tuple[str, str]] = {}
        self._elev_cache: dict[int, bool] = {}
        self._jobs: dict[int, InvokeJob] = {}
        self._background_jobs: list[InvokeJob] = []
        self._job_seq = 0
        self._closed = False
        self._need_cache_refresh = True

    # ---- lazy UIA --------------------------------------------------------
    def ensure_uia(self) -> Any:
        if self._uia is not None:
            return self._uia
        if self._init_error is not None:
            raise RuntimeError(self._init_error)
        try:
            UIA = load_uia_module()
            import comtypes.client

            try:
                uia = comtypes.client.CreateObject(UIA.CUIAutomation8, interface=UIA.IUIAutomation)
            except Exception:
                uia = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
            cache = uia.CreateCacheRequest()
            cache.TreeScope = UIA.TreeScope_Element
            cache.AutomationElementMode = UIA.AutomationElementMode_Full
            for name in CACHED_PROPERTY_NAMES:
                prop_id = getattr(UIA, name, None)
                if prop_id is None:
                    continue
                try:
                    cache.AddProperty(prop_id)
                except Exception:
                    pass
            self._UIA = UIA
            self._uia = uia
            self._cache = cache
            self._true_cond = uia.CreateTrueCondition()
            return uia
        except Exception as exc:  # pragma: no cover - depends on Windows UIA
            self._init_error = f"{type(exc).__name__}: {exc}"
            raise RuntimeError(self._init_error) from exc

    def _cached(self, el: Any, prop_name: str, default: Any = None) -> Any:
        UIA = self._UIA
        prop_id = getattr(UIA, prop_name, None)
        if prop_id is None:
            return default
        try:
            value = el.GetCachedPropertyValue(prop_id)
        except Exception:
            return default
        if value is None:
            return default
        return value

    def _cached_bool(self, el: Any, prop_name: str) -> bool:
        value = self._cached(el, prop_name, False)
        return bool(value is True or value == 1)

    # ---- Win32 window info ----------------------------------------------
    def _proc_info(self, pid: int) -> tuple[str, str]:
        if not pid:
            return "?", ""
        cached = self._proc_cache.get(pid)
        if cached is not None:
            return cached
        name, exe = "?", ""
        try:
            import psutil

            proc = psutil.Process(pid)
            name = proc.name() or "?"
            try:
                exe = proc.exe() or ""
            except Exception:
                exe = ""
        except Exception:
            pass
        if len(self._proc_cache) > 512:
            self._proc_cache.clear()
        self._proc_cache[pid] = (name, exe)
        return name, exe

    def _is_elevated_pid(self, pid: int) -> bool:
        cached = self._elev_cache.get(pid)
        if cached is not None:
            return cached
        elevated = inputs.is_target_elevated(pid, self._own_level)
        if len(self._elev_cache) > 512:
            self._elev_cache.clear()
        self._elev_cache[pid] = elevated
        return elevated

    def _window_info(self, hwnd: int, *, foreground: int | None = None) -> WindowInfo:
        title = _text_of(hwnd)
        cls = _class_of(hwnd)
        pid_val = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        process, exe_path = self._proc_info(pid)
        rect_buf = wintypes.RECT()
        rect = Rect(0, 0, 0, 0)
        if user32.GetWindowRect(hwnd, ctypes.byref(rect_buf)):
            rect = Rect(
                int(rect_buf.left),
                int(rect_buf.top),
                int(rect_buf.right - rect_buf.left),
                int(rect_buf.bottom - rect_buf.top),
            )
        owner = int(user32.GetWindow(hwnd, GW_OWNER) or 0)
        owner_enabled = True
        if owner:
            owner_enabled = bool(user32.IsWindowEnabled(owner))
        is_dialog = cls in DIALOG_CLASSES or (owner != 0 and not owner_enabled)
        modal = is_dialog and (owner != 0 or cls in DIALOG_CLASSES)
        if foreground is None:
            foreground = int(user32.GetForegroundWindow() or 0)
        return WindowInfo(
            window_id=int(hwnd),
            pid=pid,
            process=process,
            exe_path=exe_path,
            title=title,
            class_name=cls,
            rect=rect,
            foreground=int(hwnd) == foreground,
            minimized=bool(user32.IsIconic(hwnd)),
            is_dialog=is_dialog,
            modal=modal,
            elevated=self._is_elevated_pid(pid),
            owner_window_id=owner or None,
        )

    def _enum_windows(
        self, *, include_minimized: bool, include_untitled: bool
    ) -> list[WindowInfo]:
        foreground = int(user32.GetForegroundWindow() or 0)
        results: list[WindowInfo] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _callback(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                cls = _class_of(hwnd)
                if cls in SYSTEM_CLASSES:
                    return True
                if _is_cloaked(hwnd):
                    return True
                exstyle = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF
                if exstyle & WS_EX_TOOLWINDOW:
                    return True
                if not include_minimized and user32.IsIconic(hwnd):
                    return True
                title = _text_of(hwnd)
                if not title and not include_untitled:
                    return True
                info = self._window_info(hwnd, foreground=foreground)
                if not include_untitled and not info.title:
                    return True
                results.append(info)
            except Exception:
                pass
            return True

        user32.EnumWindows(_callback, 0)
        return results

    # ---- protocol: windows ----------------------------------------------
    def list_windows(
        self, include_minimized: bool = False, include_untitled: bool = False
    ) -> list[WindowInfo]:
        return self._enum_windows(
            include_minimized=include_minimized, include_untitled=include_untitled
        )

    def foreground_window_id(self) -> int | None:
        fg = int(user32.GetForegroundWindow() or 0)
        return fg or None

    def foreground_window(self) -> WindowInfo | None:
        fg = int(user32.GetForegroundWindow() or 0)
        if fg and user32.IsWindowVisible(fg) and not user32.IsIconic(fg):
            cls = _class_of(fg)
            if cls not in SYSTEM_CLASSES and not _is_cloaked(fg):
                title = _text_of(fg)
                if title:
                    return self._window_info(fg, foreground=fg)
        windows = self.list_windows(include_minimized=False)
        return windows[0] if windows else None

    def get_window(self, window_id: int) -> WindowInfo | None:
        if not window_id or not user32.IsWindow(window_id):
            return None
        return self._window_info(window_id)

    def is_window_alive(self, window_id: int) -> bool:
        return bool(window_id and user32.IsWindow(window_id))

    def focus_window(self, window_id: int) -> bool:
        info = self.get_window(window_id)
        if info is None:
            return False
        if info.elevated:
            raise ToolError(
                "elevation_required",
                f"目标窗口（{info.process}）以更高权限运行，无法切换前台",
                hint="以管理员身份运行 desksnap，或操作非提权窗口",
                details={"process": info.process, "pid": info.pid},
            )
        return inputs.force_foreground(window_id)

    def wait_input_idle(self, window_id: int, timeout_ms: int = 1000) -> bool:
        return inputs.wait_input_idle(window_id, timeout_ms)

    # ---- UIA element reading --------------------------------------------
    def _root_element(self, window_id: int) -> Any:
        uia = self.ensure_uia()
        UIA = self._UIA
        el = uia.ElementFromHandle(window_id)
        try:
            if (el.CurrentClassName or "") == "ApplicationFrameWindow":
                kids = el.FindAll(UIA.TreeScope_Children, self._true_cond)
                for i in range(kids.Length):
                    child = kids.GetElement(i)
                    try:
                        if child.CurrentClassName == "Windows.UI.Core.CoreWindow":
                            return child
                    except Exception:
                        continue
        except Exception:
            pass
        return el

    def _read_fields(self, el: Any) -> dict[str, Any]:
        UIA = self._UIA
        control_id = self._cached(el, "UIA_ControlTypePropertyId", 0)
        control_type = CONTROL_TYPE_MAP.get(int(control_id) if control_id else 0, "custom")
        patterns: list[str] = []
        for pname, prop_name in PATTERN_PROPERTIES:
            if self._cached_bool(el, prop_name):
                patterns.append(pname)
        is_password = self._cached_bool(el, "UIA_IsPasswordPropertyId")
        value: str | None = None
        if not is_password and "value" in patterns:
            raw_value = self._cached(el, "UIA_ValueValuePropertyId", "")
            if isinstance(raw_value, str) and raw_value != "":
                value = raw_value
        toggle_state = None
        if "toggle" in patterns:
            toggle_state = _map_toggle_state(self._cached(el, "UIA_ToggleToggleStatePropertyId", None))
        is_selected = None
        if "selectionitem" in patterns:
            is_selected = bool(self._cached(el, "UIA_SelectionItemIsSelectedPropertyId", False))
        expand_state = None
        if "expandcollapse" in patterns:
            expand_state = _map_expand_state(
                self._cached(el, "UIA_ExpandCollapseExpandCollapseStatePropertyId", None)
            )
        is_readonly = None
        if "value" in patterns:
            is_readonly = bool(self._cached(el, "UIA_ValueIsReadOnlyPropertyId", False))
        is_required = True if self._cached_bool(el, "UIA_IsRequiredForFormPropertyId") else None
        live = False
        try:
            live = int(self._cached(el, "UIA_LiveSettingPropertyId", 0) or 0) != 0
        except Exception:
            live = False
        rect = _parse_rect_value(self._cached(el, "UIA_BoundingRectanglePropertyId", None))
        name = self._cached(el, "UIA_NamePropertyId", "") or ""
        help_text = self._cached(el, "UIA_HelpTextPropertyId", "") or ""
        full_description = self._cached(el, "UIA_FullDescriptionPropertyId", "") or ""
        item_status = self._cached(el, "UIA_ItemStatusPropertyId", "") or ""
        try:
            rid_raw = el.GetRuntimeId()
            runtime_id = tuple(int(item) for item in rid_raw) if rid_raw else None
        except Exception:
            runtime_id = None
        try:
            native_hwnd = int(self._cached(el, "UIA_NativeWindowHandlePropertyId", 0) or 0)
        except Exception:
            native_hwnd = 0
        return {
            "control_type": control_type,
            "name": str(name) if name else "",
            "automation_id": str(self._cached(el, "UIA_AutomationIdPropertyId", "") or ""),
            "class_name": str(self._cached(el, "UIA_ClassNamePropertyId", "") or ""),
            "framework_id": str(self._cached(el, "UIA_FrameworkIdPropertyId", "") or ""),
            "process_id": int(self._cached(el, "UIA_ProcessIdPropertyId", 0) or 0),
            "value": value,
            "is_password": is_password,
            "is_enabled": bool(self._cached(el, "UIA_IsEnabledPropertyId", True)),
            "is_offscreen": bool(self._cached(el, "UIA_IsOffscreenPropertyId", False)),
            "has_focus": self._cached_bool(el, "UIA_HasKeyboardFocusPropertyId"),
            "rect": rect,
            "patterns": patterns,
            "toggle_state": toggle_state,
            "is_selected": is_selected,
            "expand_state": expand_state,
            "is_readonly": is_readonly,
            "is_required": is_required,
            "is_invalid": False,
            "help_text": str(help_text) if help_text else "",
            "full_description": str(full_description) if full_description else "",
            "item_status": str(item_status) if item_status else "",
            "live": live,
            "native_hwnd": native_hwnd,
            "runtime_id": runtime_id,
        }

    def _node_from_element(self, el: Any, *, depth: int, path: tuple[int, ...]) -> RawNode:
        fields = self._read_fields(el)
        fields.pop("process_id", None)
        return RawNode(
            depth=depth,
            path=path,
            handle=el,
            **fields,
        )

    def get_tree(
        self,
        window_id: int,
        *,
        max_depth: int = 24,
        raw_node_limit: int = 4000,
        include_offscreen: bool = False,
    ) -> TreeSnapshot:
        snap = TreeSnapshot(window_id=window_id)
        info = self.get_window(window_id)
        if info is None:
            snap.error = "no_window"
            return snap
        if info.elevated:
            snap.error = "elevation_required"
            return snap
        try:
            self.ensure_uia()
        except Exception as exc:
            snap.error = "uia_unavailable"
            snap.error_detail = str(exc)[:200]
            return snap
        try:
            root_el = self._root_element(window_id)
        except Exception as exc:
            snap.error = self._classify_com_error(exc)
            snap.error_detail = str(exc)[:200]
            return snap
        try:
            cached_root = root_el.BuildUpdatedCache(self._cache)
        except Exception as exc:
            snap.error = self._classify_com_error(exc)
            snap.error_detail = str(exc)[:200]
            return snap
        root_node = self._node_from_element(cached_root, depth=0, path=())
        snap.root = root_node
        state = {"total": 0, "visible": 0, "offscreen": 0, "raw_trunc": False, "depth_trunc": False}

        def walk(node_el: Any, parent: RawNode, depth: int, path: tuple[int, ...]) -> None:
            if depth >= max_depth:
                state["depth_trunc"] = True
                return
            try:
                arr = node_el.FindAllBuildCache(
                    self._UIA.TreeScope_Children, self._true_cond, self._cache
                )
            except Exception:
                return
            count = arr.Length
            for index in range(count):
                if state["total"] >= raw_node_limit:
                    state["raw_trunc"] = True
                    break
                try:
                    child_el = arr.GetElement(index)
                except Exception:
                    continue
                state["total"] += 1
                child_path = path + (index,)
                try:
                    node = self._node_from_element(child_el, depth=depth + 1, path=child_path)
                except Exception:
                    state["offscreen"] += 1
                    continue
                rect = node.rect
                visible = (not node.is_offscreen) and (rect is None or not rect.empty)
                if visible:
                    state["visible"] += 1
                else:
                    state["offscreen"] += 1
                    if not include_offscreen:
                        continue
                parent.children.append(node)
                if depth + 1 >= max_depth:
                    state["depth_trunc"] = True
                else:
                    walk(child_el, node, depth + 1, child_path)

        walk(cached_root, root_node, 0, ())
        snap.total_nodes = state["total"]
        snap.visible_nodes = state["visible"]
        snap.offscreen_nodes = state["offscreen"]
        snap.raw_truncated = state["raw_trunc"]
        snap.depth_truncated = state["depth_trunc"]
        return snap

    def _classify_com_error(self, exc: Exception) -> str:
        code = getattr(exc, "hresult", None)
        if code is None and getattr(exc, "args", None):
            first = exc.args[0]
            if isinstance(first, int):
                code = first
        if code is not None:
            unsigned = int(code) & 0xFFFFFFFF
            if unsigned in (0x80070005, 0x8007000E, 0x80004005) and not inputs.is_elevated():
                return "elevation_required"
        text = str(exc).casefold()
        if "access is denied" in text or "e_accessdenied" in text or "0x80070005" in text:
            return "elevation_required"
        return "no_uia_nodes"

    # ---- element search / resolution ------------------------------------
    def _build_full(self, el: Any) -> Any:
        return el.BuildUpdatedCache(self._cache)

    def find_by_runtime_id(
        self, window_id: int, runtime_id: tuple[int, ...], *, max_depth: int = 24
    ) -> Any | None:
        try:
            self.ensure_uia()
            root = self._root_element(window_id)
        except Exception:
            return None
        target = tuple(int(item) for item in runtime_id)
        try:
            rid = root.GetRuntimeId()
            if rid and tuple(int(x) for x in rid) == target:
                return self._build_full(root)
        except Exception:
            pass
        visited = 0
        limit = 5000

        def search(node_el: Any, depth: int) -> Any | None:
            nonlocal visited
            if depth >= max_depth or visited >= limit:
                return None
            try:
                arr = node_el.FindAllBuildCache(
                    self._UIA.TreeScope_Children, self._true_cond, self._cache
                )
            except Exception:
                return None
            for index in range(arr.Length):
                if visited >= limit:
                    return None
                try:
                    child = arr.GetElement(index)
                except Exception:
                    continue
                visited += 1
                try:
                    rid = child.GetRuntimeId()
                except Exception:
                    rid = None
                if rid and tuple(int(x) for x in rid) == target:
                    try:
                        return self._build_full(child)
                    except Exception:
                        return child
                found = search(child, depth + 1)
                if found is not None:
                    return found
            return None

        return search(root, 0)

    def _descriptor_matches(self, el: Any, descriptor: ElementDescriptor) -> bool:
        try:
            fields = self._read_fields(el)
        except Exception:
            return False
        if fields["control_type"] != descriptor.control_type:
            return False
        if descriptor.automation_id and fields["automation_id"]:
            return fields["automation_id"] == descriptor.automation_id
        return fields["name"] == descriptor.name

    def find_by_descriptor(
        self,
        window_id: int,
        descriptor: ElementDescriptor,
        path: tuple[int, ...],
        *,
        max_depth: int = 24,
    ) -> Any | None:
        try:
            self.ensure_uia()
            root = self._root_element(window_id)
            cached_root = self._build_full(root)
        except Exception:
            return None
        node = cached_root
        if path:
            ok = True
            for index in path:
                try:
                    arr = node.FindAllBuildCache(
                        self._UIA.TreeScope_Children, self._true_cond, self._cache
                    )
                except Exception:
                    ok = False
                    break
                if index < 0 or index >= arr.Length:
                    ok = False
                    break
                try:
                    node = arr.GetElement(index)
                except Exception:
                    ok = False
                    break
            if ok and self._descriptor_matches(node, descriptor):
                return node
        visited = 0
        limit = 5000

        def search(node_el: Any, depth: int) -> Any | None:
            nonlocal visited
            if depth >= max_depth or visited >= limit:
                return None
            try:
                arr = node_el.FindAllBuildCache(
                    self._UIA.TreeScope_Children, self._true_cond, self._cache
                )
            except Exception:
                return None
            for index in range(arr.Length):
                if visited >= limit:
                    return None
                try:
                    child = arr.GetElement(index)
                except Exception:
                    continue
                visited += 1
                if self._descriptor_matches(child, descriptor):
                    return child
                found = search(child, depth + 1)
                if found is not None:
                    return found
            return None

        return search(cached_root, 0)

    def handle_alive(self, handle: Any, runtime_id: tuple[int, ...] | None) -> bool:
        try:
            if runtime_id is None:
                int(handle.CurrentControlType)
                return True
            rid = handle.GetRuntimeId()
            if not rid:
                return False
            return tuple(int(item) for item in rid) == tuple(int(item) for item in runtime_id)
        except Exception:
            return False

    def describe(self, handle: Any) -> ElementState | None:
        try:
            fresh = handle.BuildUpdatedCache(self._cache)
            fields = self._read_fields(fresh)
        except Exception:
            return None
        return ElementState(**fields)

    def ancestors(self, handle: Any, *, limit: int = 16) -> list[dict[str, str]]:
        chain: list[dict[str, str]] = []
        try:
            walker = self.ensure_uia().ControlViewWalker
            parent = walker.GetParentElement(handle)
            guard = 0
            while parent is not None and guard < 64:
                guard += 1
                try:
                    role = CONTROL_TYPE_MAP.get(int(parent.CurrentControlType), "custom")
                    name = parent.CurrentName or ""
                    aid = parent.CurrentAutomationId or ""
                    cls = parent.CurrentClassName or ""
                except Exception:
                    break
                chain.append(
                    {"role": role, "name": name, "automation_id": aid, "class_name": cls}
                )
                try:
                    parent = walker.GetParentElement(parent)
                except Exception:
                    break
        except Exception:
            return list(reversed(chain))[-limit:]
        return list(reversed(chain))[-limit:]

    def patterns(self, handle: Any) -> set[str]:
        found: set[str] = set()
        for pname, prop_name in PATTERN_PROPERTIES:
            try:
                if self._cached_bool(handle, prop_name):
                    found.add(pname)
            except Exception:
                continue
        return found

    # ---- patterns --------------------------------------------------------
    def _get_pattern(self, handle: Any, pattern_name: str, interface_name: str) -> Any:
        UIA = self._UIA
        pattern_id = getattr(UIA, pattern_name)
        iface = getattr(UIA, interface_name)
        try:
            raw = handle.GetCurrentPattern(pattern_id)
        except Exception:
            return None
        if not raw:
            return None
        try:
            return raw.QueryInterface(iface)
        except Exception:
            return None

    def get_value(self, handle: Any) -> str | None:
        pattern = self._get_pattern(handle, "UIA_ValuePatternId", "IUIAutomationValuePattern")
        if pattern is not None:
            try:
                return str(pattern.CurrentValue)
            except Exception:
                pass
        text = self.read_text(handle)
        if text is not None:
            return text
        state = self.describe(handle)
        if (
            state is not None
            and state.native_hwnd
            and (
                state.control_type in ("edit", "document")
                or "edit" in (state.class_name or "").casefold()
            )
        ):
            return inputs.get_text_hwnd(state.native_hwnd)
        return None

    def read_text(self, handle: Any) -> str | None:
        pattern = self._get_pattern(handle, "UIA_TextPatternId", "IUIAutomationTextPattern")
        if pattern is None:
            return None
        try:
            text_range = pattern.DocumentRange
            return str(text_range.GetText(8192))
        except Exception:
            return None

    def is_readonly(self, handle: Any) -> bool:
        pattern = self._get_pattern(handle, "UIA_ValuePatternId", "IUIAutomationValuePattern")
        if pattern is None:
            return True
        try:
            return bool(pattern.CurrentIsReadOnly)
        except Exception:
            return True

    def set_value(self, handle: Any, value: str) -> bool:
        pattern = self._get_pattern(handle, "UIA_ValuePatternId", "IUIAutomationValuePattern")
        if pattern is None:
            return False
        try:
            if pattern.CurrentIsReadOnly:
                return False
            pattern.SetValue(str(value))
            return True
        except Exception:
            return False

    def _invoke_direct(self, handle: Any, action: str = "invoke") -> None:
        if action == "legacy":
            pattern = self._get_pattern(
                handle, "UIA_LegacyIAccessiblePatternId", "IUIAutomationLegacyIAccessiblePattern"
            )
            if pattern is None:
                raise ToolError("unsupported_action", "元素不支持 LegacyIAccessiblePattern")
            pattern.DoDefaultAction()
            return
        pattern = self._get_pattern(handle, "UIA_InvokePatternId", "IUIAutomationInvokePattern")
        if pattern is None:
            raise ToolError("unsupported_action", "元素不支持 InvokePattern")
        pattern.Invoke()

    def invoke_direct(self, handle: Any, action: str = "invoke") -> None:
        self._invoke_direct(handle, action)

    def _is_risky_invoke(self, framework_id: str, class_name: str) -> bool:
        # Win32/WinForms 的 UIA Invoke 走同步消息，provider 可能在模态对话框期间阻塞调用线程；
        # XAML/WPF 的 Invoke 由框架异步派发，可直接调用。
        if framework_id in ("Win32", "WinForm") or class_name.startswith("WindowsForms"):
            return True
        if framework_id in ("XAML", "WPF", "UWP", "WinUI", "WinUI3"):
            return False
        return class_name in WIN32_RISKY_CLASSES

    def begin_invoke(
        self,
        handle: Any,
        *,
        window_id: int,
        runtime_id: tuple[int, ...] | None,
        path: tuple[int, ...],
        framework_id: str,
        class_name: str,
        action: str = "invoke",
        descriptor: ElementDescriptor | None = None,
        control_type: str = "",
        name: str = "",
        automation_id: str = "",
    ) -> InvokeJob:
        self._reap_background()
        if not self._is_risky_invoke(framework_id, class_name):
            job = InvokeJob(token=0, status="done", action=action)
            try:
                self._invoke_direct(handle, action)
            except ToolError as exc:
                job.status = "error"
                job.error = exc.message
            except Exception as exc:
                job.status = "error"
                job.error = f"{type(exc).__name__}: {exc}"
            return job
        self._job_seq += 1
        token = self._job_seq
        desc = descriptor or ElementDescriptor(
            process_id=0,
            control_type=control_type,
            automation_id=automation_id,
            class_name=class_name,
            name=name,
            framework_id=framework_id,
        )
        payload = {
            "window_id": int(window_id),
            "runtime_id": list(runtime_id) if runtime_id else [],
            "path": list(path),
            "action": action,
            "descriptor": {
                "process_id": desc.process_id,
                "control_type": desc.control_type,
                "automation_id": desc.automation_id,
                "class_name": desc.class_name,
                "name": desc.name,
                "framework_id": desc.framework_id,
            },
        }
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                [sys.executable, "-u", "-m", "desksnap.invoker", json.dumps(payload, ensure_ascii=False)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
        except Exception as exc:
            return InvokeJob(token=token, status="error", error=f"无法启动调用辅助进程：{exc}", action=action)
        job = InvokeJob(token=token, status="pending", process=proc, action=action)
        self._jobs[token] = job
        return job

    def poll_invoke(self, job: InvokeJob) -> str:
        if job.status != "pending" or job.process is None:
            return job.status
        proc = job.process
        rc = proc.poll()
        if rc is None:
            return "pending"
        stdout = ""
        stderr = ""
        try:
            stdout, stderr = proc.communicate(timeout=2)
        except Exception:
            try:
                stdout = proc.stdout.read() if proc.stdout else ""
            except Exception:
                stdout = ""
        ok = False
        error = ""
        for line in reversed((stdout or "").strip().splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                data = json.loads(line)
            except Exception:
                continue
            ok = bool(data.get("ok"))
            error = str(data.get("error") or "")
            break
        if rc == 0 and ok:
            job.status = "done"
        else:
            job.status = "error"
            job.error = error or (stderr or "").strip()[:400] or f"辅助进程退出码 {rc}"
        return job.status

    def end_invoke(self, job: InvokeJob) -> None:
        if job.token and self._jobs.pop(job.token, None) is not None:
            if job.status == "pending":
                self._background_jobs.append(job)

    def _reap_background(self) -> None:
        keep: list[InvokeJob] = []
        now = time.time()
        for job in self._background_jobs:
            status = self.poll_invoke(job)
            if status == "pending":
                if now - getattr(job, "created_at", now) > 300:
                    self._kill_job(job)
                else:
                    keep.append(job)
        self._background_jobs = keep

    @staticmethod
    def _kill_job(job: InvokeJob) -> None:
        proc = job.process
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            proc.communicate(timeout=1)
        except Exception:
            pass

    def toggle(self, handle: Any) -> str:
        pattern = self._get_pattern(handle, "UIA_TogglePatternId", "IUIAutomationTogglePattern")
        if pattern is None:
            raise ToolError("unsupported_action", "元素不支持 TogglePattern", hint="可改用 click(ref) 切换")
        try:
            pattern.Toggle()
        except Exception as exc:
            raise ToolError("action_failed", f"TogglePattern.Toggle 失败：{type(exc).__name__}") from exc
        try:
            state = int(handle.GetCurrentPropertyValue(self._UIA.UIA_ToggleToggleStatePropertyId))
            mapped = _map_toggle_state(state)
            if mapped:
                return mapped
        except Exception:
            pass
        try:
            return _map_toggle_state(int(pattern.CurrentToggleState)) or "unknown"
        except Exception:
            return "unknown"

    def select_item(self, handle: Any) -> bool:
        pattern = self._get_pattern(
            handle, "UIA_SelectionItemPatternId", "IUIAutomationSelectionItemPattern"
        )
        if pattern is None:
            return False
        try:
            pattern.Select()
            return True
        except Exception as exc:
            raise ToolError("action_failed", f"SelectionItemPattern.Select 失败：{type(exc).__name__}") from exc

    def expand_collapse(self, handle: Any, *, expand: bool | None = None) -> str:
        pattern = self._get_pattern(
            handle, "UIA_ExpandCollapsePatternId", "IUIAutomationExpandCollapsePattern"
        )
        if pattern is None:
            raise ToolError("unsupported_action", "元素不支持 ExpandCollapsePattern")
        try:
            current = int(pattern.CurrentExpandCollapseState)
        except Exception:
            current = 0
        if expand is None:
            expand = current != 1
        try:
            if expand:
                pattern.Expand()
            else:
                pattern.Collapse()
        except Exception as exc:
            raise ToolError(
                "action_failed", f"ExpandCollapsePattern 调用失败：{type(exc).__name__}"
            ) from exc
        try:
            return _map_expand_state(int(pattern.CurrentExpandCollapseState)) or "unknown"
        except Exception:
            return "expanded" if expand else "collapsed"

    def scroll_pattern(self, handle: Any, direction: str, amount: int) -> bool:
        pattern = self._get_pattern(handle, "UIA_ScrollPatternId", "IUIAutomationScrollPattern")
        if pattern is None:
            return False
        UIA = self._UIA
        repeats = max(1, min(5, int(round(amount / 600)) or 1))
        try:
            for _ in range(repeats):
                if direction == "down":
                    pattern.Scroll(UIA.ScrollAmount_NoAmount, UIA.ScrollAmount_LargeIncrement)
                elif direction == "up":
                    pattern.Scroll(UIA.ScrollAmount_NoAmount, UIA.ScrollAmount_LargeDecrement)
                elif direction == "right":
                    pattern.Scroll(UIA.ScrollAmount_LargeIncrement, UIA.ScrollAmount_NoAmount)
                else:
                    pattern.Scroll(UIA.ScrollAmount_LargeDecrement, UIA.ScrollAmount_NoAmount)
            return True
        except Exception:
            return False

    def scroll_into_view(self, handle: Any) -> bool:
        pattern = self._get_pattern(
            handle, "UIA_ScrollItemPatternId", "IUIAutomationScrollItemPattern"
        )
        if pattern is None:
            return False
        try:
            pattern.ScrollIntoView()
            return True
        except Exception:
            return False

    def set_focus(self, handle: Any) -> bool:
        with inputs.GLOBAL_INPUT_LOCK:
            try:
                handle.SetFocus()
                return True
            except Exception:
                return False

    def bounding_rect(self, handle: Any) -> Rect | None:
        try:
            value = handle.GetCurrentPropertyValue(self._UIA.UIA_BoundingRectanglePropertyId)
            rect = _parse_rect_value(value)
            if rect is not None:
                return rect
        except Exception:
            pass
        try:
            return _parse_rect_value(handle.CurrentBoundingRectangle)
        except Exception:
            return None

    # ---- input -----------------------------------------------------------
    def desktop_interactive(self) -> bool:
        try:
            return bool(inputs.desktop_state().get("interactive"))
        except Exception:
            return False

    def use_message_input(self) -> bool:
        if self._input_mode == "message":
            return True
        if self._input_mode == "sendinput":
            return False
        return not self.desktop_interactive()

    @staticmethod
    def _message_editable(state: ElementState) -> bool:
        if state.control_type in ("edit", "document", "combobox", "spinner"):
            return True
        cls = (state.class_name or "").casefold()
        return "edit" in cls or "richedit" in cls or "textbox" in cls

    def input_guard(self):
        return inputs.GLOBAL_INPUT_LOCK

    @staticmethod
    def _wrap_input(fn) -> None:
        try:
            fn()
        except ToolError:
            raise
        except inputs.InputError as exc:
            raise ToolError(
                "action_failed",
                f"输入注入失败：{exc}",
                hint="确认桌面未锁定/断开，目标窗口未以更高权限运行",
            ) from exc

    def message_click(self, handle: Any, button: str, count: int) -> bool:
        state = self.describe(handle)
        if state is None or not state.native_hwnd:
            return False
        rect = state.rect or self.bounding_rect(handle)
        if rect is None or rect.empty:
            return False
        x, y = rect.center
        self._wrap_input(
            lambda: inputs.post_click_hwnd(
                state.native_hwnd, x, y, button, count, class_name=state.class_name
            )
        )
        return True

    def message_type(self, handle: Any, text: str) -> bool:
        state = self.describe(handle)
        if state is None or not state.native_hwnd or not self._message_editable(state):
            return False
        if state.is_readonly is True:
            return False

        def run() -> None:
            if not inputs.append_text_hwnd(state.native_hwnd, text):
                raise inputs.InputError("目标控件不接受文本消息（可能不是标准编辑控件）")

        self._wrap_input(run)
        return True

    def message_press(self, handle: Any, keys: str) -> bool:
        state = self.describe(handle)
        if state is None or not state.native_hwnd:
            return False
        lowered = keys.strip().casefold()
        if (
            lowered in ("enter", "return")
            and state.control_type in ("edit", "document")
            and self._message_editable(state)
        ):
            # 无真实焦点时向编辑控件投递 VK_RETURN 可能被窗口消息循环当成默认按钮（AcceptButton）触发；
            # 对 edit/document 改为消息追加换行，提交表单请点击对应按钮 token。
            def run_newline() -> None:
                if not inputs.append_text_hwnd(state.native_hwnd, "\r\n"):
                    raise inputs.InputError("目标控件不接受文本消息（无法插入换行）")

            self._wrap_input(run_newline)
            return True
        self._wrap_input(lambda: inputs.post_chord_hwnd(state.native_hwnd, keys))
        return True

    def message_set_value(self, handle: Any, value: str) -> bool:
        state = self.describe(handle)
        if (
            state is None
            or not state.native_hwnd
            or state.is_readonly is True
            or not self._message_editable(state)
        ):
            return False

        def run() -> None:
            if not inputs.set_text_hwnd(state.native_hwnd, value):
                raise inputs.InputError("目标控件不接受 WM_SETTEXT/EM_REPLACESEL 消息")

        self._wrap_input(run)
        return True

    def message_scroll(
        self,
        handle: Any | None,
        window_id: int,
        direction: str,
        amount: int,
    ) -> bool:
        if handle is not None:
            state = self.describe(handle)
            if state is None or not state.native_hwnd:
                return False
            hwnd = state.native_hwnd
            rect = state.rect or self.bounding_rect(handle)
        else:
            info = self.get_window(window_id)
            if info is None:
                return False
            hwnd = info.window_id
            rect = info.rect
        if rect is None or rect.empty:
            return False
        x, y = rect.center
        self._wrap_input(lambda: inputs.post_wheel_hwnd(hwnd, x, y, direction, amount))
        return True

    def message_hover(self, handle: Any) -> bool:
        state = self.describe(handle)
        if state is None or not state.native_hwnd:
            return False
        rect = state.rect or self.bounding_rect(handle)
        if rect is None or rect.empty:
            return False
        x, y = rect.center
        self._wrap_input(lambda: inputs.post_mouse_move_hwnd(state.native_hwnd, x, y))
        return True

    def click_point(self, x: int, y: int, button: str, count: int) -> None:
        if self.use_message_input():
            hwnd = inputs.window_at_point(int(round(x)), int(round(y)))
            if not hwnd:
                raise ToolError(
                    "action_failed",
                    "当前使用窗口消息输入，但坐标处没有可接收消息的窗口",
                    hint="改用 token 动作（snapshot/click/fill），或确认目标窗口存在",
                    details={"x": x, "y": y},
                )
            self._wrap_input(
                lambda: inputs.post_click_hwnd(hwnd, int(round(x)), int(round(y)), button, count)
            )
            return
        self._wrap_input(lambda: inputs.click_pointer(x, y, button, count))

    def move_mouse(self, x: int, y: int) -> None:
        self._wrap_input(lambda: inputs.move_pointer(x, y))

    def mouse_wheel(self, x: int, y: int, direction: str, amount: int) -> None:
        self._wrap_input(lambda: inputs.wheel_pointer(x, y, direction, amount))

    def type_text(self, text: str) -> None:
        self._wrap_input(lambda: inputs.type_unicode(text))

    def press_keys(self, keys: str) -> None:
        self._wrap_input(lambda: inputs.send_chord(keys))

    # ---- misc ------------------------------------------------------------
    @staticmethod
    def _capture_printwindow(hwnd: int, rect: Rect) -> Any:
        """Render a window via PrintWindow/GetDIBits without screen capture (works headless)."""
        from PIL import Image

        width, height = int(rect.width), int(rect.height)
        if width <= 0 or height <= 0:
            raise RuntimeError("窗口矩形为空")
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        gdi32.GetDIBits.restype = ctypes.c_int
        user32.GetWindowDC.argtypes = [wintypes.HWND]
        user32.GetWindowDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        user32.PrintWindow.restype = wintypes.BOOL

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

        hdc_window = user32.GetWindowDC(hwnd)
        if not hdc_window:
            raise RuntimeError("GetWindowDC 失败")
        hdc_mem = gdi32.CreateCompatibleDC(hdc_window)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_window, width, height)
        if not hdc_mem or not hbmp:
            user32.ReleaseDC(hwnd, hdc_window)
            raise RuntimeError("创建兼容位图失败")
        old = gdi32.SelectObject(hdc_mem, hbmp)
        try:
            rendered = user32.PrintWindow(hwnd, hdc_mem, 2)  # PW_RENDERFULLCONTENT
            if not rendered:
                user32.PrintWindow(hwnd, hdc_mem, 0)
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height  # top-down
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0  # BI_RGB
            buffer = ctypes.create_string_buffer(width * height * 4)
            lines = gdi32.GetDIBits(
                hdc_mem, hbmp, 0, height, ctypes.addressof(buffer), ctypes.byref(bmi), 0
            )
            if not lines:
                raise RuntimeError("GetDIBits 失败")
            return Image.frombuffer(
                "RGBA", (width, height), buffer, "raw", "BGRA", 0, 1
            ).convert("RGB")
        finally:
            gdi32.SelectObject(hdc_mem, old)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(hwnd, hdc_window)

    def screenshot(self, window_id: int) -> bytes:
        info = self.get_window(window_id)
        if info is None:
            raise ToolError("screenshot_failed", "目标窗口不存在")
        try:
            from PIL import ImageGrab

            rect = info.rect
            if rect.width <= 0 or rect.height <= 0:
                raise ToolError("screenshot_failed", "目标窗口矩形为空，无法截图")
            image = None
            if self.desktop_interactive():
                try:
                    left = max(0, rect.x)
                    top = max(0, rect.y)
                    right = rect.x + rect.width
                    bottom = rect.y + rect.height
                    if right > left and bottom > top:
                        image = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
                except Exception:
                    image = None
            if image is None:
                # 无交互桌面（RDP 断开/锁屏）或屏幕捕获失败：退回 PrintWindow 窗口渲染
                try:
                    image = self._capture_printwindow(info.window_id, rect)
                except Exception as exc:
                    raise ToolError(
                        "screenshot_failed",
                        f"截图失败：{type(exc).__name__}: {exc}",
                        hint="确认目标窗口存在且未最小化；UWP 挂起窗口可能无法渲染",
                    ) from exc
            buf = io.BytesIO()
            image.save(buf, format="PNG")
            return buf.getvalue()
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                "screenshot_failed",
                f"截图失败：{type(exc).__name__}: {exc}",
                hint="确认桌面可交互且窗口未被最小化",
            ) from exc

    def health(self) -> dict[str, Any]:
        uia_ok = True
        uia_error = ""
        try:
            self.ensure_uia()
        except Exception as exc:
            uia_ok = False
            uia_error = str(exc)[:200]
        desktop = inputs.desktop_state()
        interactive = bool(desktop.get("interactive"))
        message_mode = self._input_mode == "message" or (
            self._input_mode == "auto" and not interactive
        )
        return {
            "backend": "windows_uia",
            "uia_available": uia_ok,
            "uia_error": uia_error or None,
            "input_backend": "sendinput",
            "input_mode": self._input_mode,
            "input_route": "message" if message_mode else "sendinput",
            "dpi_awareness": inputs.dpi_state(),
            "elevated": inputs.is_elevated(),
            "monitors": inputs.list_monitors(),
            "desktop_interactive": interactive,
            "desktop_reason": desktop.get("reason") or None,
            "vision_available": False,
            "vision_mode": "off (M3)",
        }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for job in list(self._jobs.values()) + list(self._background_jobs):
            self._kill_job(job)
        self._jobs.clear()
        self._background_jobs.clear()
        self._cache = None
        self._true_cond = None
        self._uia = None
        if self._com_owned:
            try:
                import comtypes

                comtypes.CoUninitialize()
            except Exception:
                pass
            self._com_owned = False
