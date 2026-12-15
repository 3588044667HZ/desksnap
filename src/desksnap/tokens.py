from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from .backends.base import DesktopBackend, ElementDescriptor, RawNode, WindowInfo
from .errors import ToolError

WINDOW_REF_RE = re.compile(r"^w[1-9]\d*$")
ELEMENT_REF_RE = re.compile(r"^e[1-9]\d*$")
MAX_ELEMENT_ENTRIES = 4000

STALE_HINT = "重新调用 snapshot 或 query 获取最新 ref"


@dataclass
class WindowToken:
    ref: str
    window_id: int
    pid: int
    process: str
    title: str
    class_name: str
    alive: bool = True
    created_at: float = field(default_factory=time.time)
    dead_reason: str | None = None


@dataclass
class ElementToken:
    ref: str
    window_ref: str
    runtime_id: tuple[int, ...] | None
    descriptor: ElementDescriptor
    path: tuple[int, ...]
    patterns: tuple[str, ...]
    is_password: bool
    generation: int
    control_type: str
    name: str
    created_at: float = field(default_factory=time.time)
    last_seen_generation: int = 0
    handle: Any = None
    expired: bool = False
    expired_reason: str | None = None


@dataclass
class ResolvedElement:
    ref: str
    window: WindowToken
    entry: ElementToken
    handle: Any


class TokenRegistry:
    """Per-session window/element token registry.

    Only touched inside the owning session actor thread.
    """

    def __init__(self) -> None:
        self.windows: dict[str, WindowToken] = {}
        self.elements: dict[str, ElementToken] = {}
        self.hwnd_to_ref: dict[int, str] = {}
        self.identity_to_ref: dict[tuple[Any, ...], str] = {}
        self.issued_refs: set[str] = set()
        self.next_window = 1
        self.next_element = 1
        self.generation = 1
        self.last_foreground_hwnd: int | None = None
        self.foreground_initialized = False

    # ---- generation -----------------------------------------------------
    def sync_foreground(self, foreground_hwnd: int | None) -> bool:
        if not self.foreground_initialized:
            self.foreground_initialized = True
            self.last_foreground_hwnd = foreground_hwnd
            return False
        if foreground_hwnd != self.last_foreground_hwnd:
            self.last_foreground_hwnd = foreground_hwnd
            self.bump_generation("foreground_changed")
            return True
        return False

    def bump_generation(self, reason: str) -> None:
        self.generation += 1
        for entry in self.elements.values():
            if entry.generation < self.generation and not entry.expired:
                entry.expired = True
                entry.expired_reason = reason
                entry.handle = None
        self._prune()

    def _prune(self) -> None:
        if len(self.elements) <= MAX_ELEMENT_ENTRIES:
            return
        removable = [
            ref
            for ref, entry in self.elements.items()
            if entry.expired
        ]
        for ref in removable[: max(0, len(self.elements) - MAX_ELEMENT_ENTRIES)]:
            self.elements.pop(ref, None)

    # ---- windows --------------------------------------------------------
    def register_window(self, info: WindowInfo) -> WindowToken:
        ref = self.hwnd_to_ref.get(info.window_id)
        if ref is not None:
            win = self.windows.get(ref)
            if win is not None and win.alive:
                if win.pid == info.pid:
                    win.title = info.title
                    win.process = info.process
                    win.class_name = info.class_name
                    return win
                self.mark_window_dead(win.ref, "window_replaced")
            if self.hwnd_to_ref.get(info.window_id) == ref:
                self.hwnd_to_ref.pop(info.window_id, None)
        new_ref = f"w{self.next_window}"
        self.next_window += 1
        win = WindowToken(
            ref=new_ref,
            window_id=info.window_id,
            pid=info.pid,
            process=info.process,
            title=info.title,
            class_name=info.class_name,
        )
        self.windows[new_ref] = win
        self.hwnd_to_ref[info.window_id] = new_ref
        self.issued_refs.add(new_ref)
        return win

    def update_window(self, win: WindowToken, info: WindowInfo) -> None:
        win.title = info.title
        win.process = info.process
        win.class_name = info.class_name
        win.pid = info.pid

    def mark_window_dead(self, ref: str, reason: str = "window_closed") -> None:
        win = self.windows.get(ref)
        if win is None:
            return
        win.alive = False
        win.dead_reason = reason
        if self.hwnd_to_ref.get(win.window_id) == ref:
            self.hwnd_to_ref.pop(win.window_id, None)
        now = time.time()
        for entry in self.elements.values():
            if entry.window_ref == ref and not entry.expired:
                entry.expired = True
                entry.expired_reason = reason
                entry.handle = None
                entry.expired_at = now  # type: ignore[attr-defined]

    def prune_dead_windows(self, backend: DesktopBackend) -> list[str]:
        dead: list[str] = []
        for win in list(self.windows.values()):
            if win.alive and not backend.is_window_alive(win.window_id):
                self.mark_window_dead(win.ref, "window_closed")
                dead.append(win.ref)
        return dead

    def get_window(self, ref: str) -> WindowToken:
        if not isinstance(ref, str) or not WINDOW_REF_RE.match(ref):
            raise ToolError(
                "invalid_argument",
                f"窗口 token 格式非法：{ref!r}",
                hint="窗口 token 形如 w1；可调用 window_list 获取",
            )
        win = self.windows.get(ref)
        if win is None:
            if ref in self.issued_refs:
                raise ToolError(
                    "stale_ref",
                    f"窗口引用已失效：{ref}",
                    hint="调用 window_list 获取最新窗口 token",
                    details={"ref": ref, "reason": "window_closed"},
                )
            raise ToolError(
                "window_not_found",
                f"窗口 token 不存在：{ref}",
                hint="调用 window_list 或 snapshot 获取窗口 token",
                details={"ref": ref},
            )
        if not win.alive:
            raise ToolError(
                "stale_ref",
                f"窗口已关闭：{ref}（{win.title or win.class_name}）",
                hint="调用 window_list 获取最新窗口 token，或重新 snapshot",
                details={"ref": ref, "reason": win.dead_reason or "window_closed"},
            )
        return win

    # ---- elements -------------------------------------------------------
    def _identity(self, window_ref: str, node: RawNode) -> tuple[Any, ...]:
        if node.runtime_id:
            return ("rid", window_ref, tuple(node.runtime_id))
        return (
            "desc",
            window_ref,
            node.control_type,
            node.automation_id,
            node.class_name,
            node.name,
            tuple(node.path),
        )

    def register_element(
        self, window: WindowToken, node: RawNode, generation: int | None = None
    ) -> ElementToken:
        gen = self.generation if generation is None else generation
        key = self._identity(window.ref, node)
        existing_ref = self.identity_to_ref.get(key)
        if existing_ref is not None:
            entry = self.elements.get(existing_ref)
            if entry is not None and not entry.expired:
                entry.descriptor = self._descriptor(node)
                entry.path = tuple(node.path)
                entry.patterns = tuple(node.patterns)
                entry.is_password = bool(node.is_password)
                entry.control_type = node.control_type
                entry.name = node.name
                entry.handle = node.handle
                entry.last_seen_generation = gen
                return entry
        ref = f"e{self.next_element}"
        self.next_element += 1
        entry = ElementToken(
            ref=ref,
            window_ref=window.ref,
            runtime_id=tuple(node.runtime_id) if node.runtime_id else None,
            descriptor=self._descriptor(node),
            path=tuple(node.path),
            patterns=tuple(node.patterns),
            is_password=bool(node.is_password),
            generation=gen,
            control_type=node.control_type,
            name=node.name,
            last_seen_generation=gen,
            handle=node.handle,
        )
        self.elements[ref] = entry
        self.identity_to_ref[key] = ref
        self.issued_refs.add(ref)
        return entry

    @staticmethod
    def _descriptor(node: RawNode) -> ElementDescriptor:
        return ElementDescriptor(
            process_id=0,
            control_type=node.control_type,
            automation_id=node.automation_id,
            class_name=node.class_name,
            name=node.name,
            framework_id=node.framework_id,
        )

    def expire_element(self, ref: str, reason: str) -> None:
        entry = self.elements.get(ref)
        if entry is not None and not entry.expired:
            entry.expired = True
            entry.expired_reason = reason
            entry.handle = None

    def get_element(self, ref: str) -> ElementToken:
        if not isinstance(ref, str) or not ref.strip():
            raise ToolError("invalid_argument", "ref 不能为空", hint="ref 形如 e12")
        cleaned = ref.strip()
        entry = self.elements.get(cleaned)
        if entry is None:
            raise ToolError(
                "stale_ref",
                f"元素 ref 不存在或已失效：{cleaned}",
                hint=STALE_HINT,
                details={"ref": cleaned, "reason": "unknown_ref"},
            )
        if entry.expired:
            raise ToolError(
                "stale_ref",
                f"元素引用已失效：{cleaned}（{self._expired_text(entry)}）",
                hint=STALE_HINT,
                details={
                    "ref": cleaned,
                    "reason": entry.expired_reason or "expired",
                    "window_ref": entry.window_ref,
                },
            )
        if entry.generation != self.generation:
            self.expire_element(cleaned, "generation_changed")
            raise ToolError(
                "stale_ref",
                f"元素引用已过期：{cleaned}（窗口或前台已变化）",
                hint=STALE_HINT,
                details={
                    "ref": cleaned,
                    "reason": "generation_changed",
                    "window_ref": entry.window_ref,
                },
            )
        return entry

    @staticmethod
    def _expired_text(entry: ElementToken) -> str:
        return {
            "foreground_changed": "前台窗口已切换",
            "window_closed": "窗口已关闭",
            "window_replaced": "窗口已被替换",
            "not_found": "控件已不存在",
            "element_disappeared": "控件已不存在",
        }.get(entry.expired_reason or "", "已过期")

    def release_handles(self) -> None:
        """Release cached COM handles inside the owning actor thread before CoUninitialize."""
        for entry in self.elements.values():
            entry.handle = None
        self.identity_to_ref.clear()

    # ---- stats ----------------------------------------------------------
    def counts(self) -> tuple[int, int]:
        return len(self.windows), len(self.elements)


def resolve_window(
    registry: TokenRegistry, backend: DesktopBackend, ref: str
) -> tuple[WindowToken, WindowInfo]:
    win = registry.get_window(ref)
    info = backend.get_window(win.window_id)
    if info is None:
        registry.mark_window_dead(win.ref, "window_closed")
        raise ToolError(
            "stale_ref",
            f"窗口已关闭：{win.ref}（{win.title or win.class_name}）",
            hint="调用 window_list 获取最新窗口 token，或重新 snapshot",
            details={"ref": win.ref, "reason": "window_closed"},
        )
    if info.pid != win.pid:
        registry.mark_window_dead(win.ref, "window_replaced")
        raise ToolError(
            "stale_ref",
            f"窗口已被替换：{win.ref}（原进程已退出，HWND 被复用）",
            hint="调用 window_list 获取最新窗口 token，或重新 snapshot",
            details={"ref": win.ref, "reason": "window_replaced"},
        )
    registry.update_window(win, info)
    return win, info


def resolve_element(
    registry: TokenRegistry, backend: DesktopBackend, ref: str
) -> ResolvedElement:
    entry = registry.get_element(ref)
    win = registry.get_window(entry.window_ref)
    if not backend.is_window_alive(win.window_id):
        registry.mark_window_dead(win.ref, "window_closed")
        raise ToolError(
            "stale_ref",
            f"元素引用已失效：{win.ref} 窗口已关闭",
            hint=STALE_HINT,
            details={"ref": entry.ref, "window_ref": win.ref, "reason": "window_closed"},
        )
    handle = entry.handle
    if handle is not None and backend.handle_alive(handle, entry.runtime_id):
        return ResolvedElement(ref=entry.ref, window=win, entry=entry, handle=handle)
    entry.handle = None
    if entry.runtime_id is not None:
        found = backend.find_by_runtime_id(win.window_id, entry.runtime_id)
        if found is not None:
            entry.handle = found
            return ResolvedElement(ref=entry.ref, window=win, entry=entry, handle=found)
    found = backend.find_by_descriptor(
        win.window_id, entry.descriptor, entry.path
    )
    if found is not None:
        entry.handle = found
        return ResolvedElement(ref=entry.ref, window=win, entry=entry, handle=found)
    registry.expire_element(entry.ref, "not_found")
    raise ToolError(
        "stale_ref",
        f"元素已不存在：{entry.ref}（{entry.control_type} {entry.name or ''}）".strip(),
        hint=STALE_HINT,
        details={
            "ref": entry.ref,
            "window_ref": win.ref,
            "reason": "not_found",
        },
    )
