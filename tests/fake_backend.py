from __future__ import annotations

import threading
import time
from contextlib import nullcontext
from typing import Any, Callable

from desksnap.backends.base import (
    ElementDescriptor,
    ElementState,
    InvokeJob,
    RawNode,
    Rect,
    TreeSnapshot,
    WindowInfo,
)
from desksnap.errors import ToolError

def _make_png(width: int = 8, height: int = 8) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), (30, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


TINY_PNG = _make_png()


def to_rect(value: Any) -> Rect | None:
    if value is None:
        return None
    if isinstance(value, Rect):
        return value
    if isinstance(value, (tuple, list)) and len(value) == 4:
        return Rect(int(value[0]), int(value[1]), int(value[2]), int(value[3]))
    if hasattr(value, "x"):
        return Rect(int(value.x), int(value.y), int(value.width), int(value.height))
    return None


class FakeNode:
    def __init__(
        self,
        control_type: str = "button",
        name: str = "",
        *,
        automation_id: str = "",
        class_name: str = "",
        framework_id: str = "Fake",
        value: str | None = None,
        is_password: bool = False,
        enabled: bool = True,
        offscreen: bool = False,
        has_focus: bool = False,
        rect: Any = (10, 10, 120, 30),
        patterns: list[str] | None = None,
        toggle_state: str | None = None,
        is_selected: bool | None = None,
        expand_state: str | None = None,
        is_readonly: Any = False,
        is_required: Any = False,
        is_invalid: bool = False,
        help_text: str = "",
        full_description: str = "",
        item_status: str = "",
        live: bool = False,
        native_hwnd: int = 0,
        runtime_id: tuple[int, ...] | None = None,
        children: list["FakeNode"] | None = None,
        on_invoke: Callable[..., Any] | None = None,
        on_toggle: Callable[..., Any] | None = None,
        on_set_value: Callable[..., Any] | None = None,
        on_expand: Callable[..., Any] | None = None,
        on_select: Callable[..., Any] | None = None,
        fail_invoke: bool = False,
        value_set_raises: bool = False,
        value_set_noop: bool = False,
        defer_invoke_ticks: int = 0,
        removed: bool = False,
    ) -> None:
        self.control_type = control_type
        self.name = name
        self.automation_id = automation_id
        self.class_name = class_name
        self.framework_id = framework_id
        self.value = value
        self.is_password = is_password
        self.enabled = enabled
        self.offscreen = offscreen
        self.has_focus = has_focus
        self.rect = to_rect(rect)
        self.patterns = list(patterns if patterns is not None else [])
        self.toggle_state = toggle_state
        self.is_selected = is_selected
        self.expand_state = expand_state
        self.is_readonly = is_readonly
        self.is_required = is_required
        self.is_invalid = is_invalid
        self.help_text = help_text
        self.full_description = full_description
        self.item_status = item_status
        self.live = live
        self.native_hwnd = int(native_hwnd or 0)
        self.runtime_id = runtime_id
        self.children: list[FakeNode] = list(children or [])
        self.on_invoke = on_invoke
        self.on_toggle = on_toggle
        self.on_set_value = on_set_value
        self.on_expand = on_expand
        self.on_select = on_select
        self.fail_invoke = fail_invoke
        self.value_set_raises = value_set_raises
        self.value_set_noop = value_set_noop
        self.defer_invoke_ticks = defer_invoke_ticks
        self.removed = removed
        self.parent: FakeNode | None = None
        self._backend: FakeBackend | None = None
        self.seq: int | None = None


class FakeWindow:
    def __init__(
        self,
        window_id: int,
        title: str,
        *,
        pid: int = 1000,
        process: str = "fake.exe",
        exe_path: str = r"C:\Fake\fake.exe",
        class_name: str = "FakeWindow",
        rect: Any = (0, 0, 800, 600),
        minimized: bool = False,
        elevated: bool = False,
        is_dialog: bool = False,
        modal: bool | None = None,
        owner_window_id: int | None = None,
        children: list[FakeNode] | None = None,
        title_updates: bool = True,
    ) -> None:
        self.window_id = window_id
        self.title = title
        self.pid = pid
        self.process = process
        self.exe_path = exe_path
        self.class_name = class_name
        self.rect = to_rect(rect) or Rect(0, 0, 800, 600)
        self.minimized = minimized
        self.elevated = elevated
        self.is_dialog = is_dialog
        self.modal = is_dialog if modal is None else modal
        self.owner_window_id = owner_window_id
        self.root = FakeNode(
            "window",
            title,
            automation_id="",
            class_name=class_name,
            rect=self.rect,
            children=list(children or []),
            patterns=["window"],
        )


class FakeBackend:
    """In-memory DesktopBackend used by unit tests (no real desktop required)."""

    def __init__(self) -> None:
        self.windows: dict[int, FakeWindow] = {}
        self.foreground_id: int | None = None
        self._window_seq = 100
        self._node_seq = 0
        self._invoke_seq = 0
        self.fake_pending: dict[int, dict[str, Any]] = {}
        self.clicks: list[tuple[int, int, str, int]] = []
        self.moves: list[tuple[int, int]] = []
        self.wheels: list[tuple[int, int, str, int]] = []
        self.typed: list[str] = []
        self.keys: list[str] = []
        self.focused: list[Any] = []
        self.invoked: list[Any] = []
        self.selected: list[Any] = []
        self.scrolled: list[tuple[Any, str, int]] = []
        self.interactive: bool = True
        self.force_message: bool = False
        self.focus_calls: int = 0
        self.message_clicks: list[tuple[Any, str, int]] = []
        self.message_typed: list[tuple[Any, str]] = []
        self.message_keys: list[tuple[Any, str]] = []
        self.message_values: list[tuple[Any, str]] = []
        self.message_scrolls: list[tuple[Any, str, int]] = []
        self.message_moves: list[Any] = []
        self.tree_calls: list[int] = []
        self.enter_count = 0
        self.fail_focus = False
        self.fail_set_focus = False
        self.fail_screenshot = False
        self.health_override: dict[str, Any] = {}
        self.on_click_point: Callable[..., Any] | None = None
        self.on_enter: Callable[..., Any] | None = None
        self.on_arrow: Callable[..., Any] | None = None
        self.on_tree: Callable[..., Any] | None = None
        self.on_screenshot: Callable[..., Any] | None = None
        self._select_all_node: FakeNode | None = None
        self._closed = False
        self._lock = threading.RLock()

    # ---- construction helpers ------------------------------------------
    def add_window(
        self,
        title: str = "Fake Window",
        children: list[FakeNode] | None = None,
        *,
        window_id: int | None = None,
        **kwargs: Any,
    ) -> FakeWindow:
        with self._lock:
            if window_id is None:
                self._window_seq += 1
                window_id = self._window_seq
            window = FakeWindow(
                window_id, title, children=children, **kwargs
            )
            self.windows[window_id] = window
            self._prepare_window(window)
            if self.foreground_id is None and not window.minimized and not window.is_dialog:
                self.foreground_id = window_id
            return window

    def _prepare_window(self, window: FakeWindow) -> None:
        def visit(node: FakeNode, parent: FakeNode | None) -> None:
            node.parent = parent
            node._backend = self
            if node.seq is None:
                self._node_seq += 1
                node.seq = self._node_seq
            if node.runtime_id is None:
                node.runtime_id = (4242, node.seq)
            node.rect = to_rect(node.rect)
            for child in node.children:
                visit(child, node)

        visit(window.root, None)

    def foreground_window_id(self) -> int | None:
        if self.foreground_id in self.windows:
            return self.foreground_id
        return None

    def _info(self, window: FakeWindow) -> WindowInfo:
        return WindowInfo(
            window_id=window.window_id,
            pid=window.pid,
            process=window.process,
            exe_path=window.exe_path,
            title=window.title,
            class_name=window.class_name,
            rect=window.rect,
            foreground=window.window_id == self.foreground_id,
            minimized=window.minimized,
            is_dialog=window.is_dialog,
            modal=window.modal,
            elevated=window.elevated,
            owner_window_id=window.owner_window_id,
        )

    def list_windows(
        self, include_minimized: bool = False, include_untitled: bool = False
    ) -> list[WindowInfo]:
        out: list[WindowInfo] = []
        for window in list(self.windows.values()):
            if window.minimized and not include_minimized:
                continue
            if not window.title and not include_untitled:
                continue
            out.append(self._info(window))
        return out

    def foreground_window(self) -> WindowInfo | None:
        if self.foreground_id in self.windows:
            win = self.windows[self.foreground_id]
            if not win.minimized:
                return self._info(win)
        for window in self.windows.values():
            if not window.minimized:
                return self._info(window)
        return None

    def get_window(self, window_id: int) -> WindowInfo | None:
        window = self.windows.get(window_id)
        return self._info(window) if window is not None else None

    def is_window_alive(self, window_id: int) -> bool:
        return window_id in self.windows

    def focus_window(self, window_id: int) -> bool:
        window = self.windows.get(window_id)
        if window is None:
            return False
        self.focus_calls += 1
        if window.elevated:
            raise ToolError("elevation_required", "目标窗口权限更高")
        if self.fail_focus:
            return False
        window.minimized = False
        self.foreground_id = window_id
        return True

    def wait_input_idle(self, window_id: int, timeout_ms: int = 1000) -> bool:
        return True

    # ---- tree / handles -------------------------------------------------
    def _raw_node(self, node: FakeNode, depth: int, path: tuple[int, ...]) -> RawNode:
        return RawNode(
            control_type=node.control_type,
            name=node.name,
            automation_id=node.automation_id,
            class_name=node.class_name,
            framework_id=node.framework_id,
            value=node.value,
            is_password=node.is_password,
            is_enabled=node.enabled,
            is_offscreen=node.offscreen,
            has_focus=node.has_focus,
            rect=node.rect,
            patterns=list(node.patterns),
            toggle_state=node.toggle_state,
            is_selected=node.is_selected,
            expand_state=node.expand_state,
            is_readonly=node.is_readonly,
            is_required=node.is_required,
            is_invalid=node.is_invalid,
            help_text=node.help_text,
            full_description=node.full_description,
            item_status=node.item_status,
            live=node.live,
            native_hwnd=node.native_hwnd,
            runtime_id=tuple(node.runtime_id) if node.runtime_id else None,
            path=path,
            depth=depth,
            handle=node,
        )

    def get_tree(
        self,
        window_id: int,
        *,
        max_depth: int = 24,
        raw_node_limit: int = 4000,
        include_offscreen: bool = False,
    ) -> TreeSnapshot:
        window = self.windows.get(window_id)
        if window is None:
            return TreeSnapshot(window_id=window_id, error="no_window")
        if window.elevated:
            return TreeSnapshot(window_id=window_id, error="elevation_required")
        self.tree_calls.append(window_id)
        if self.on_tree is not None:
            result = self.on_tree(self, window)
            if isinstance(result, TreeSnapshot):
                return result
        snap = TreeSnapshot(window_id=window_id)
        root_raw = self._raw_node(window.root, 0, ())
        snap.root = root_raw
        state = {"total": 0, "visible": 0, "offscreen": 0, "raw_trunc": False, "depth_trunc": False}

        def walk(node: FakeNode, parent_raw: RawNode, depth: int, path: tuple[int, ...]) -> None:
            if depth >= max_depth:
                state["depth_trunc"] = True
                return
            for index, child in enumerate(node.children):
                if state["total"] >= raw_node_limit:
                    state["raw_trunc"] = True
                    break
                state["total"] += 1
                rect = to_rect(child.rect)
                visible = (not child.offscreen) and (rect is None or not rect.empty)
                if visible:
                    state["visible"] += 1
                else:
                    state["offscreen"] += 1
                    if not include_offscreen:
                        continue
                raw = self._raw_node(child, depth + 1, path + (index,))
                parent_raw.children.append(raw)
                if depth + 1 >= max_depth:
                    state["depth_trunc"] = True
                else:
                    walk(child, raw, depth + 1, path + (index,))

        walk(window.root, root_raw, 0, ())
        snap.total_nodes = state["total"]
        snap.visible_nodes = state["visible"]
        snap.offscreen_nodes = state["offscreen"]
        snap.raw_truncated = state["raw_trunc"]
        snap.depth_truncated = state["depth_trunc"]
        return snap

    def _iter_nodes(self, window: FakeWindow):
        for child in window.root.children:
            yield from self._iter_subtree(child)

    def _iter_subtree(self, node: FakeNode):
        yield node
        for child in node.children:
            yield from self._iter_subtree(child)

    def find_by_runtime_id(
        self, window_id: int, runtime_id: tuple[int, ...], *, max_depth: int = 24
    ) -> Any | None:
        window = self.windows.get(window_id)
        if window is None:
            return None
        target = tuple(runtime_id)
        for node in self._iter_nodes(window):
            if node.runtime_id and tuple(node.runtime_id) == target and not node.removed:
                return node
        return None

    def _descriptor_matches(self, node: FakeNode, descriptor: ElementDescriptor) -> bool:
        if node.removed or node.control_type != descriptor.control_type:
            return False
        if descriptor.automation_id and node.automation_id:
            return node.automation_id == descriptor.automation_id
        return node.name == descriptor.name

    def find_by_descriptor(
        self,
        window_id: int,
        descriptor: ElementDescriptor,
        path: tuple[int, ...],
        *,
        max_depth: int = 24,
    ) -> Any | None:
        window = self.windows.get(window_id)
        if window is None:
            return None
        node = window.root
        ok = bool(path)
        for index in path:
            if index < 0 or index >= len(node.children):
                ok = False
                break
            node = node.children[index]
        if ok and self._descriptor_matches(node, descriptor):
            return node
        for candidate in self._iter_nodes(window):
            if self._descriptor_matches(candidate, descriptor):
                return candidate
        return None

    def handle_alive(self, handle: Any, runtime_id: tuple[int, ...] | None) -> bool:
        if not isinstance(handle, FakeNode):
            return False
        if handle.removed or handle._backend is not self:
            return False
        if runtime_id is None:
            return True
        return handle.runtime_id is not None and tuple(handle.runtime_id) == tuple(runtime_id)

    def describe(self, handle: Any) -> ElementState | None:
        if not self.handle_alive(handle, None):
            return None
        node: FakeNode = handle
        return ElementState(
            control_type=node.control_type,
            name=node.name,
            automation_id=node.automation_id,
            class_name=node.class_name,
            framework_id=node.framework_id,
            process_id=0,
            value=node.value,
            is_password=node.is_password,
            is_enabled=node.enabled,
            is_offscreen=node.offscreen,
            has_focus=node.has_focus,
            rect=node.rect,
            patterns=list(node.patterns),
            toggle_state=node.toggle_state,
            is_selected=node.is_selected,
            expand_state=node.expand_state,
            is_readonly=node.is_readonly,
            is_required=node.is_required,
            is_invalid=node.is_invalid,
            help_text=node.help_text,
            full_description=node.full_description,
            item_status=node.item_status,
            live=node.live,
            native_hwnd=node.native_hwnd,
            runtime_id=tuple(node.runtime_id) if node.runtime_id else None,
        )

    def ancestors(self, handle: Any, *, limit: int = 16) -> list[dict[str, str]]:
        node = handle if isinstance(handle, FakeNode) else None
        chain: list[dict[str, str]] = []
        while node is not None and node.parent is not None:
            parent = node.parent
            chain.append(
                {
                    "role": parent.control_type,
                    "name": parent.name,
                    "automation_id": parent.automation_id,
                    "class_name": parent.class_name,
                }
            )
            node = parent
        return list(reversed(chain))[-limit:]

    def patterns(self, handle: Any) -> set[str]:
        return set(handle.patterns) if isinstance(handle, FakeNode) else set()

    def get_value(self, handle: Any) -> str | None:
        node = handle if isinstance(handle, FakeNode) else None
        if node is None or node.removed:
            return None
        if node.value is None:
            return None
        return str(node.value)

    def read_text(self, handle: Any) -> str | None:
        return self.get_value(handle)

    def is_readonly(self, handle: Any) -> bool:
        return bool(handle.is_readonly)

    def set_value(self, handle: Any, value: str) -> bool:
        node: FakeNode = handle
        if node.value_set_raises:
            raise RuntimeError("SetValue 失败")
        if "value" not in node.patterns or node.is_readonly:
            return False
        if node.on_set_value is not None:
            result = node.on_set_value(self, node, value)
            if result is False:
                return False
        if not node.value_set_noop:
            node.value = value
        return True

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
        node: FakeNode = handle
        self.invoked.append(node)
        if node.fail_invoke or node.removed:
            return InvokeJob(token=0, status="error", error="InvokePattern 模拟失败", action=action)
        if node.defer_invoke_ticks > 0:
            self._invoke_seq += 1
            token = self._invoke_seq
            self.fake_pending[token] = {
                "node": node,
                "ticks": node.defer_invoke_ticks,
                "action": action,
            }
            return InvokeJob(token=token, status="pending", action=action)
        try:
            if node.on_invoke is not None:
                node.on_invoke(self, node)
        except Exception as exc:  # noqa: BLE001
            return InvokeJob(token=0, status="error", error=f"{type(exc).__name__}: {exc}", action=action)
        return InvokeJob(token=0, status="done", action=action)

    def poll_invoke(self, job: InvokeJob) -> str:
        if job.status != "pending":
            return job.status
        entry = self.fake_pending.get(job.token)
        if entry is None:
            job.status = "done"
            return job.status
        entry["ticks"] -= 1
        if entry["ticks"] > 0:
            return "pending"
        node: FakeNode = entry["node"]
        self.fake_pending.pop(job.token, None)
        try:
            if node.on_invoke is not None:
                node.on_invoke(self, node)
        except Exception as exc:  # noqa: BLE001
            job.status = "error"
            job.error = f"{type(exc).__name__}: {exc}"
            return job.status
        job.status = "done"
        return job.status

    def end_invoke(self, job: InvokeJob) -> None:
        if job.token:
            self.fake_pending.pop(job.token, None)

    def toggle(self, handle: Any) -> str:
        node: FakeNode = handle
        if "toggle" not in node.patterns:
            raise ToolError("unsupported_action", "元素不支持 TogglePattern")
        if node.on_toggle is not None:
            result = node.on_toggle(self, node)
            if result is not None:
                node.toggle_state = str(result)
        else:
            node.toggle_state = "off" if node.toggle_state == "on" else "on"
        return node.toggle_state or "on"

    def select_item(self, handle: Any) -> bool:
        node: FakeNode = handle
        if "selectionitem" not in node.patterns:
            return False
        self.selected.append(node)
        if node.on_select is not None:
            result = node.on_select(self, node)
            return True if result is None else bool(result)
        node.is_selected = True
        return True

    def expand_collapse(self, handle: Any, *, expand: bool | None = None) -> str:
        node: FakeNode = handle
        if "expandcollapse" not in node.patterns:
            raise ToolError("unsupported_action", "元素不支持 ExpandCollapsePattern")
        current = node.expand_state or "collapsed"
        if expand is None:
            expand = current != "expanded"
        node.expand_state = "expanded" if expand else "collapsed"
        if node.on_expand is not None:
            node.on_expand(self, node, node.expand_state)
        return node.expand_state

    def scroll_pattern(self, handle: Any, direction: str, amount: int) -> bool:
        node: FakeNode = handle
        if "scroll" not in node.patterns:
            return False
        self.scrolled.append((node, direction, amount))
        return True

    def scroll_into_view(self, handle: Any) -> bool:
        return True

    def set_focus(self, handle: Any) -> bool:
        if self.fail_set_focus:
            return False
        node: FakeNode = handle
        self.focused.append(node)
        for window in self.windows.values():
            for item in self._iter_nodes(window):
                item.has_focus = False
        node.has_focus = True
        return True

    def bounding_rect(self, handle: Any) -> Rect | None:
        node = handle if isinstance(handle, FakeNode) else None
        return node.rect if node is not None else None

    def input_guard(self):
        return nullcontext()

    def desktop_interactive(self) -> bool:
        return bool(self.interactive)

    def use_message_input(self) -> bool:
        return bool(self.force_message or not self.interactive)

    @staticmethod
    def _is_editable_node(node: FakeNode) -> bool:
        if node.control_type in ("edit", "document", "combobox", "spinner"):
            return True
        cls = (node.class_name or "").casefold()
        return "edit" in cls or "textbox" in cls

    def message_click(self, handle: Any, button: str, count: int) -> bool:
        node: FakeNode = handle
        if not isinstance(node, FakeNode) or node.removed or not node.native_hwnd:
            return False
        self.message_clicks.append((node, button, count))
        if button == "left" and count == 1 and node.on_invoke is not None:
            node.on_invoke(self, node)
        return True

    def message_type(self, handle: Any, text: str) -> bool:
        node: FakeNode = handle
        if (
            not isinstance(node, FakeNode)
            or node.removed
            or not node.native_hwnd
            or node.is_readonly is True
            or not self._is_editable_node(node)
        ):
            return False
        self.message_typed.append((node, text))
        node.value = (node.value or "") + text
        return True

    def message_press(self, handle: Any, keys: str) -> bool:
        node: FakeNode = handle
        if not isinstance(node, FakeNode) or node.removed or not node.native_hwnd:
            return False
        self.message_keys.append((node, keys))
        lowered = keys.strip().casefold()
        if (
            lowered in ("enter", "return")
            and node.control_type in ("edit", "document")
            and self._is_editable_node(node)
        ):
            node.value = (node.value or "") + "\r\n"
            return True
        self._apply_keys(node, keys)
        return True

    def message_set_value(self, handle: Any, value: str) -> bool:
        node: FakeNode = handle
        if (
            not isinstance(node, FakeNode)
            or node.removed
            or not node.native_hwnd
            or node.is_readonly is True
            or not self._is_editable_node(node)
        ):
            return False
        self.message_values.append((node, value))
        if node.on_set_value is not None:
            result = node.on_set_value(self, node, value)
            if result is False:
                return False
        if not node.value_set_noop:
            node.value = value
        return True

    def message_scroll(
        self,
        handle: Any | None,
        window_id: int,
        direction: str,
        amount: int,
    ) -> bool:
        if handle is not None:
            node: FakeNode = handle
            if not isinstance(node, FakeNode) or node.removed or not node.native_hwnd:
                return False
        elif window_id not in self.windows:
            return False
        self.message_scrolls.append((handle, direction, int(amount)))
        return True

    def message_hover(self, handle: Any) -> bool:
        node: FakeNode = handle
        if not isinstance(node, FakeNode) or node.removed or not node.native_hwnd:
            return False
        self.message_moves.append(node)
        return True

    def click_point(self, x: int, y: int, button: str, count: int) -> None:
        self.clicks.append((int(x), int(y), button, count))
        if self.on_click_point is not None:
            self.on_click_point(self, x, y, button, count)

    def move_mouse(self, x: int, y: int) -> None:
        self.moves.append((int(x), int(y)))

    def mouse_wheel(self, x: int, y: int, direction: str, amount: int) -> None:
        self.wheels.append((int(x), int(y), direction, int(amount)))

    def type_text(self, text: str) -> None:
        self.typed.append(text)
        target = self._select_all_node
        if target is not None:
            target.value = text
            self._select_all_node = None
            return
        focused = None
        for window in self.windows.values():
            for node in self._iter_nodes(window):
                if node.has_focus and "value" in node.patterns and not node.is_readonly:
                    focused = node
                    break
            if focused is not None:
                break
        if focused is not None:
            focused.value = (focused.value or "") + text

    def press_keys(self, keys: str) -> None:
        self.keys.append(keys)
        focused = None
        for window in self.windows.values():
            for node in self._iter_nodes(window):
                if node.has_focus:
                    focused = node
                    break
            if focused is not None:
                break
        self._apply_keys(focused, keys)

    def _apply_keys(self, node: FakeNode | None, keys: str) -> None:
        lowered = keys.replace(" ", "").casefold()
        if lowered in ("ctrl+a", "control+a"):
            if node is not None:
                self._select_all_node = node
        elif lowered in ("delete", "del", "backspace", "back"):
            if self._select_all_node is not None:
                self._select_all_node.value = ""
                self._select_all_node = None
            elif node is not None:
                node.value = ""
        elif lowered in ("enter", "return"):
            self.enter_count += 1
            if self.on_enter is not None:
                self.on_enter(self, node)
        elif lowered in ("down", "up", "left", "right"):
            if self.on_arrow is not None:
                self.on_arrow(self, lowered, node)

    def screenshot(self, window_id: int) -> bytes:
        if self.fail_screenshot or window_id not in self.windows:
            raise ToolError("screenshot_failed", "模拟截图失败")
        if self.on_screenshot is not None:
            data = self.on_screenshot(self, self.windows[window_id])
            if isinstance(data, (bytes, bytearray)):
                return bytes(data)
        return TINY_PNG

    def health(self) -> dict[str, Any]:
        base = {
            "backend": "fake",
            "uia_available": True,
            "uia_error": None,
            "input_backend": "fake",
            "dpi_awareness": "per_monitor_v2",
            "elevated": False,
            "monitors": [{"primary": True, "width": 1920, "height": 1080, "dpi": 96}],
            "desktop_interactive": True,
            "desktop_reason": None,
            "vision_available": False,
            "vision_mode": "off (M3)",
        }
        base.update(self.health_override)
        return base

    def close(self) -> None:
        self._closed = True

    # ---- simulation helpers ---------------------------------------------
    def open_dialog(
        self,
        parent: FakeWindow,
        *,
        title: str = "Confirm Action",
        message: str = "Continue with this action?",
        buttons: tuple[str, ...] | list[str] = ("是(Y)", "否(N)"),
        on_close: Callable[[FakeBackend, str], None] | None = None,
        dialog_type: str = "message_box",
        extra_children: list[FakeNode] | None = None,
    ) -> FakeWindow:
        children: list[FakeNode] = [
            FakeNode("text", message, patterns=[], rect=(20, 20, 260, 20))
        ]
        if extra_children:
            children.extend(extra_children)

        def make_button(label: str) -> FakeNode:
            def click(backend: FakeBackend, node: FakeNode) -> None:
                backend.close_dialog(dialog, result_label=label, on_close=on_close)

            return FakeNode(
                "button",
                label,
                patterns=["invoke"],
                rect=(20 + 100 * len(children), 80, 80, 28),
                on_invoke=click,
            )

        for label in buttons:
            children.append(make_button(label))
        dialog = self.add_window(
            title,
            children,
            pid=parent.pid,
            process=parent.process,
            exe_path=parent.exe_path,
            class_name="#32770" if dialog_type == "message_box" else "FakeDialog",
            rect=(150, 150, 360, 160),
            is_dialog=True,
            modal=True,
            owner_window_id=parent.window_id,
        )
        self.foreground_id = dialog.window_id
        return dialog

    def close_dialog(
        self,
        dialog: FakeWindow,
        *,
        result_label: str = "",
        on_close: Callable[[FakeBackend, str], None] | None = None,
    ) -> None:
        self.windows.pop(dialog.window_id, None)
        if on_close is not None:
            on_close(self, result_label)
        if dialog.owner_window_id in self.windows:
            self.foreground_id = dialog.owner_window_id

    def remove_node(self, node: FakeNode) -> None:
        node.removed = True
        for parent in self._all_nodes():
            if node in parent.children:
                parent.children.remove(node)
                break

    def _all_nodes(self) -> list[FakeNode]:
        out: list[FakeNode] = []
        for window in self.windows.values():
            out.append(window.root)
            out.extend(self._iter_nodes(window))
        return out
