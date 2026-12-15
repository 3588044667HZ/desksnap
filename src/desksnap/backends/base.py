from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, ContextManager, Protocol, runtime_checkable


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.width // 2, self.y + self.height // 2

    @property
    def empty(self) -> bool:
        return self.width <= 0 or self.height <= 0

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass
class WindowInfo:
    window_id: int
    pid: int
    process: str
    title: str
    class_name: str
    rect: Rect
    exe_path: str = ""
    foreground: bool = False
    minimized: bool = False
    is_dialog: bool = False
    modal: bool = False
    elevated: bool = False
    owner_window_id: int | None = None
    content_window_id: int | None = None

    def public(self, ref: str | None = None) -> dict[str, Any]:
        return {
            "ref": ref,
            "title": self.title,
            "app": self.process,
            "pid": self.pid,
            "focused": bool(self.foreground and not self.minimized),
            "minimized": bool(self.minimized),
        }


@dataclass
class RawNode:
    control_type: str
    name: str = ""
    automation_id: str = ""
    class_name: str = ""
    framework_id: str = ""
    value: str | None = None
    is_password: bool = False
    is_enabled: bool = True
    is_offscreen: bool = False
    has_focus: bool = False
    rect: Rect | None = None
    patterns: list[str] = field(default_factory=list)
    toggle_state: str | None = None
    is_selected: bool | None = None
    expand_state: str | None = None
    is_readonly: bool | None = None
    is_required: bool | None = None
    is_invalid: bool = False
    help_text: str = ""
    full_description: str = ""
    item_status: str = ""
    live: bool = False
    native_hwnd: int = 0
    runtime_id: tuple[int, ...] | None = None
    path: tuple[int, ...] = ()
    depth: int = 0
    children: list["RawNode"] = field(default_factory=list)
    handle: Any = None

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass
class TreeSnapshot:
    window_id: int
    root: RawNode | None = None
    total_nodes: int = 0
    visible_nodes: int = 0
    offscreen_nodes: int = 0
    error: str | None = None
    raw_truncated: bool = False
    depth_truncated: bool = False
    error_detail: str = ""


@dataclass(frozen=True)
class ElementDescriptor:
    process_id: int
    control_type: str
    automation_id: str
    class_name: str
    name: str
    framework_id: str


@dataclass
class ElementState:
    control_type: str
    name: str = ""
    automation_id: str = ""
    class_name: str = ""
    framework_id: str = ""
    process_id: int = 0
    value: str | None = None
    is_password: bool = False
    is_enabled: bool = True
    is_offscreen: bool = False
    has_focus: bool = False
    rect: Rect | None = None
    patterns: list[str] = field(default_factory=list)
    toggle_state: str | None = None
    is_selected: bool | None = None
    expand_state: str | None = None
    is_readonly: bool | None = None
    is_required: bool | None = None
    is_invalid: bool = False
    help_text: str = ""
    full_description: str = ""
    item_status: str = ""
    live: bool = False
    native_hwnd: int = 0
    runtime_id: tuple[int, ...] | None = None


@dataclass
class InvokeJob:
    token: int
    status: str = "pending"  # pending | done | error
    error: str | None = None
    process: Any = None
    action: str = "invoke"
    created_at: float = field(default_factory=time.time)


@runtime_checkable
class DesktopBackend(Protocol):
    def list_windows(
        self, include_minimized: bool = False, include_untitled: bool = False
    ) -> list[WindowInfo]: ...

    def foreground_window(self) -> WindowInfo | None: ...

    def foreground_window_id(self) -> int | None: ...

    def get_window(self, window_id: int) -> WindowInfo | None: ...

    def is_window_alive(self, window_id: int) -> bool: ...

    def focus_window(self, window_id: int) -> bool: ...

    def wait_input_idle(self, window_id: int, timeout_ms: int = 1000) -> bool: ...

    def get_tree(
        self,
        window_id: int,
        *,
        max_depth: int = 24,
        raw_node_limit: int = 4000,
        include_offscreen: bool = False,
    ) -> TreeSnapshot: ...

    def find_by_runtime_id(
        self, window_id: int, runtime_id: tuple[int, ...], *, max_depth: int = 24
    ) -> Any | None: ...

    def find_by_descriptor(
        self,
        window_id: int,
        descriptor: ElementDescriptor,
        path: tuple[int, ...],
        *,
        max_depth: int = 24,
    ) -> Any | None: ...

    def handle_alive(
        self, handle: Any, runtime_id: tuple[int, ...] | None
    ) -> bool: ...

    def describe(self, handle: Any) -> ElementState | None: ...

    def ancestors(
        self, handle: Any, *, limit: int = 16
    ) -> list[dict[str, str]]: ...

    def patterns(self, handle: Any) -> set[str]: ...

    def get_value(self, handle: Any) -> str | None: ...

    def is_readonly(self, handle: Any) -> bool: ...

    def set_value(self, handle: Any, value: str) -> bool: ...

    def read_text(self, handle: Any) -> str | None: ...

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
    ) -> InvokeJob: ...

    def poll_invoke(self, job: InvokeJob) -> str: ...

    def end_invoke(self, job: InvokeJob) -> None: ...

    def toggle(self, handle: Any) -> str: ...

    def select_item(self, handle: Any) -> bool: ...

    def expand_collapse(
        self, handle: Any, *, expand: bool | None = None
    ) -> str: ...

    def scroll_pattern(self, handle: Any, direction: str, amount: int) -> bool: ...

    def scroll_into_view(self, handle: Any) -> bool: ...

    def set_focus(self, handle: Any) -> bool: ...

    def bounding_rect(self, handle: Any) -> Rect | None: ...

    def desktop_interactive(self) -> bool: ...

    def use_message_input(self) -> bool: ...

    def input_guard(self) -> ContextManager[Any]: ...

    def message_click(self, handle: Any, button: str, count: int) -> bool: ...

    def message_type(self, handle: Any, text: str) -> bool: ...

    def message_press(self, handle: Any, keys: str) -> bool: ...

    def message_set_value(self, handle: Any, value: str) -> bool: ...

    def message_scroll(
        self,
        handle: Any | None,
        window_id: int,
        direction: str,
        amount: int,
    ) -> bool: ...

    def message_hover(self, handle: Any) -> bool: ...

    def click_point(self, x: int, y: int, button: str, count: int) -> None: ...

    def move_mouse(self, x: int, y: int) -> None: ...

    def mouse_wheel(self, x: int, y: int, direction: str, amount: int) -> None: ...

    def type_text(self, text: str) -> None: ...

    def press_keys(self, keys: str) -> None: ...

    def screenshot(self, window_id: int) -> bytes: ...

    def health(self) -> dict[str, Any]: ...

    def close(self) -> None: ...
