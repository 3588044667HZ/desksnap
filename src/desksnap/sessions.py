from __future__ import annotations

import logging
import queue
import re
import threading
import time
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .backends.base import DesktopBackend, TreeSnapshot, WindowInfo
from .config import Settings
from .errors import ToolError
from .policy import normalize_app_list
from .snapshot import (
    RenderedSnapshot,
    SnapshotDigest,
    diagnostics,
    make_digest,
    render_snapshot,
    tree_digest,
    window_line,
)
from .tokens import TokenRegistry, WindowToken, resolve_window

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
AUTO_DIALOG_MODES = ("off", "accept", "dismiss")
RAW_NODE_LIMIT = 4000


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def empty_stats(registry: TokenRegistry) -> dict[str, Any]:
    return {
        "raw_nodes": 0,
        "visible_nodes": 0,
        "retained_nodes": 0,
        "rendered_nodes": 0,
        "rendered_elements": 0,
        "chars": 0,
        "truncated": False,
        "truncation_reason": None,
        "interactive_count": 0,
        "raw_truncated": False,
        "depth_truncated": False,
        "generation": registry.generation,
        "mode": "uia",
    }


@dataclass
class SnapshotOutcome:
    window: WindowInfo | None
    window_token: WindowToken | None
    rendered: RenderedSnapshot
    digest: SnapshotDigest
    empty_reason: str | None = None
    diagnostics: dict[str, Any] | None = None
    error_detail: str = ""
    foreground_hwnd: int | None = None

    @property
    def window_public(self) -> dict[str, Any] | None:
        if self.window is None or self.window_token is None:
            return None
        return self.window.public(self.window_token.ref)


class SessionActor:
    def __init__(
        self,
        name: str,
        settings: Settings,
        *,
        readonly: bool = False,
        auto_dialog: str = "off",
        allow_apps: tuple[str, ...] = (),
        deny_apps: tuple[str, ...] = (),
        owner: str = "local",
        backend_factory: Callable[[Settings, "SessionActor"], DesktopBackend] | None = None,
    ) -> None:
        self.name = name
        self.settings = settings
        self.readonly = bool(readonly)
        self.auto_dialog = auto_dialog
        self.allow_apps = tuple(allow_apps)
        self.deny_apps = tuple(deny_apps)
        self.owner = owner
        self.created_at = utc_now()
        self.last_used = time.monotonic()
        self.registry = TokenRegistry()
        self.backend: DesktopBackend | None = None
        self.last_snapshot: SnapshotDigest | None = None
        self.pending_dialog: dict[str, Any] | None = None
        self.pending_dialog_window: str | None = None
        self.pending_dialog_hwnd: int | None = None
        self._backend_factory = backend_factory
        self._queue: queue.Queue = queue.Queue()
        self._lifecycle_lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._run, name=f"desksnap-{name}", daemon=True
        )
        self._closed = False
        self.timeouts = 0

    # ---- lifecycle ------------------------------------------------------
    @property
    def closed(self) -> bool:
        return self._closed

    def start(self) -> None:
        with self._lifecycle_lock:
            self._thread.start()
            self._submit(self._bootstrap, self.settings.command_timeout)
            self.last_used = time.monotonic()

    def _bootstrap(self, ) -> None:
        if self._backend_factory is not None:
            self.backend = self._backend_factory(self.settings, self)
        else:
            from .backends.windows_uia import WindowsUiaBackend

            self.backend = WindowsUiaBackend(input_mode=self.settings.input_mode)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                break
            future, fn = item
            if future.cancelled():
                continue
            try:
                result = fn()
            except BaseException as exc:  # noqa: BLE001
                if not future.done():
                    future.set_exception(exc)
            else:
                if not future.done():
                    future.set_result(result)

    def _submit(self, fn: Callable[[], Any], timeout: float) -> Any:
        future: Future = Future()
        self._queue.put((future, fn))
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            self.timeouts += 1
            raise ToolError(
                "timeout",
                f"会话 {self.name} 操作超时（{timeout}s）",
                hint="目标应用可能无响应；稍后重试或提高 --command-timeout",
                details={"session": self.name, "timeout": timeout},
            ) from exc

    def call(self, fn: Callable[[], Any], timeout: float | None = None) -> Any:
        with self._lifecycle_lock:
            if self._closed:
                raise ToolError(
                    "session_closed",
                    f"会话 {self.name} 已关闭",
                    hint="先调用 session_open 重新打开会话",
                )
            try:
                return self._submit(fn, timeout or self.settings.command_timeout)
            finally:
                self.last_used = time.monotonic()

    def close(self) -> None:
        with self._lifecycle_lock:
            if self._closed:
                return
            try:
                self._submit(self._close_backend, 5.0)
            except Exception:
                log.warning("关闭会话 %s 的后端失败", self.name, exc_info=True)
            self._closed = True
            self._queue.put(None)
            self._thread.join(timeout=5.0)

    def _close_backend(self) -> None:
        # COM pointers must be released on the actor thread before CoUninitialize.
        self.registry.release_handles()
        self.pending_dialog = None
        self.pending_dialog_window = None
        self.pending_dialog_hwnd = None
        if self.backend is not None:
            self.backend.close()

    def info(self) -> dict[str, Any]:
        windows, elements = self.registry.counts()
        return {
            "name": self.name,
            "readonly": self.readonly,
            "auto_dialog": self.auto_dialog,
            "allow_apps": list(self.allow_apps),
            "deny_apps": list(self.deny_apps),
            "owner": self.owner,
            "created_at": self.created_at,
            "closed": self._closed,
            "windows": windows,
            "elements": elements,
            "pending_dialog": self.pending_dialog is not None,
        }

    # ---- observation helpers (actor thread only) ------------------------
    def sync_foreground_state(self) -> int | None:
        """Sync real foreground HWND only when an interactive desktop exists.

        On a disconnected/locked RDP session GetForegroundWindow returns 0/invalid and
        fluctuates; treat it as None so tokens are not invalidated spuriously. Windows
        still close/replace through prune_dead_windows + per-resolve liveness checks.
        """
        backend = self.backend
        if backend is None:
            return None
        fg = backend.foreground_window_id() if backend.desktop_interactive() else None
        self.registry.sync_foreground(fg)
        self.registry.prune_dead_windows(backend)
        return fg

    def _zero_outcome(
        self,
        registry: TokenRegistry,
        *,
        window: WindowInfo | None,
        token: WindowToken | None,
        reason: str,
        stats: dict[str, Any] | None = None,
        detail: str = "",
        foreground_hwnd: int | None = None,
    ) -> SnapshotOutcome:
        stats = stats if stats is not None else empty_stats(registry)
        wline = window_line(window, token.ref) if window is not None and token is not None else ""
        rendered = RenderedSnapshot(text="", window_line=wline, stats=stats)
        digest = SnapshotDigest(
            window_ref=token.ref if token is not None else None,
            window_line=wline,
            lines={},
            text="",
            generation=registry.generation,
            stats=dict(stats),
        )
        return SnapshotOutcome(
            window=window,
            window_token=token,
            rendered=rendered,
            digest=digest,
            empty_reason=reason,
            diagnostics=diagnostics(reason, stats, detail),
            error_detail=detail,
            foreground_hwnd=foreground_hwnd,
        )

    def capture_snapshot(
        self,
        window_ref: str | None = None,
        *,
        mode: str = "auto",
        prefer: str | None = None,
        max_nodes: int | None = None,
        max_chars: int | None = None,
    ) -> SnapshotOutcome:
        backend = self.backend
        registry = self.registry
        if backend is None:
            raise ToolError("backend_dead", "会话后端尚未初始化", hint="重新打开会话")
        settings = self.settings
        nodes_budget = settings.snapshot_max_nodes if max_nodes is None else int(max_nodes)
        chars_budget = settings.snapshot_max_chars if max_chars is None else int(max_chars)
        fg = self.sync_foreground_state()

        if window_ref is not None:
            token, info = resolve_window(registry, backend, window_ref)
        else:
            info = backend.foreground_window()
            if info is None:
                outcome = self._zero_outcome(
                    registry,
                    window=None,
                    token=None,
                    reason="no_window",
                    foreground_hwnd=fg,
                )
                self.last_snapshot = outcome.digest
                return outcome
            token = registry.register_window(info)
        registry.update_window(token, info)
        if info.minimized:
            outcome = self._zero_outcome(
                registry,
                window=info,
                token=token,
                reason="window_minimized",
                foreground_hwnd=fg,
            )
            self.last_snapshot = outcome.digest
            return outcome
        if info.elevated:
            outcome = self._zero_outcome(
                registry,
                window=info,
                token=token,
                reason="elevation_required",
                foreground_hwnd=fg,
            )
            self.last_snapshot = outcome.digest
            return outcome

        tree = backend.get_tree(info.window_id, max_depth=24, raw_node_limit=RAW_NODE_LIMIT)
        if tree.error:
            reason = tree.error
            if reason not in ("no_window", "elevation_required", "uia_unavailable"):
                reason = "no_uia_nodes"
            outcome = self._zero_outcome(
                registry,
                window=info,
                token=token,
                reason=reason,
                detail=tree.error_detail,
                foreground_hwnd=fg,
            )
            self.last_snapshot = outcome.digest
            return outcome

        rendered = render_snapshot(
            tree,
            info,
            token.ref,
            registry,
            max_nodes=nodes_budget,
            max_chars=chars_budget,
            prefer=prefer,
        )
        reason: str | None = None
        if tree.total_nodes == 0:
            reason = "no_uia_nodes"
        elif tree.visible_nodes == 0:
            reason = "all_offscreen"
        elif rendered.retained_count == 0:
            reason = "no_meaningful_nodes"
        elif rendered.empty_reason == "render_budget" or not rendered.text:
            reason = "render_budget"

        digest = make_digest(rendered, token.ref, registry.generation)
        outcome = SnapshotOutcome(
            window=info,
            window_token=token,
            rendered=rendered,
            digest=digest,
            empty_reason=reason,
            diagnostics=diagnostics(reason, rendered.stats) if reason else None,
            foreground_hwnd=fg,
        )
        if reason is not None:
            outcome.rendered.text = ""
            outcome.digest.text = ""
        self.last_snapshot = digest
        return outcome

    def observe_digest(self, window_id: int | None = None) -> tuple[str, int | None]:
        """Cheap tree digest for settle: specific window (headless/message mode) or foreground."""
        backend = self.backend
        registry = self.registry
        if backend is None:
            return "no-backend", None
        interactive = backend.desktop_interactive()
        fg = backend.foreground_window_id() if interactive else None
        if window_id is not None:
            info = backend.get_window(window_id)
            if info is None:
                return f"closed:{window_id}:{fg}", None
            registry.prune_dead_windows(backend)
            tree = backend.get_tree(
                window_id, max_depth=24, raw_node_limit=RAW_NODE_LIMIT
            )
            if tree.error:
                digest = f"{window_id}:{fg}:{tree.error}:{tree.total_nodes}"
            else:
                digest = (
                    f"{window_id}:{fg}:{tree.total_nodes}:"
                    f"{tree_digest(tree, foreground_hwnd=fg)}"
                )
            return digest, window_id
        info = backend.foreground_window()
        if info is None:
            return f"none:{fg}", None
        registry.prune_dead_windows(backend)
        tree = backend.get_tree(info.window_id, max_depth=24, raw_node_limit=RAW_NODE_LIMIT)
        if tree.error:
            digest = f"{info.window_id}:{fg}:{tree.error}:{tree.total_nodes}"
        else:
            digest = (
                f"{info.window_id}:{fg}:{tree.total_nodes}:"
                f"{tree_digest(tree, foreground_hwnd=fg)}"
            )
        return digest, info.window_id

    def observe_foreground_digest(self) -> tuple[str, int | None]:
        return self.observe_digest(None)

    def tree_for_window(self, window_id: int) -> TreeSnapshot:
        assert self.backend is not None
        return self.backend.get_tree(window_id, max_depth=24, raw_node_limit=RAW_NODE_LIMIT)


class SessionRegistry:
    def __init__(
        self,
        settings: Settings,
        backend_factory: Callable[[Settings, SessionActor], DesktopBackend] | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self._backend_factory = backend_factory
        self._lock = threading.Lock()
        self._sessions: dict[str, SessionActor] = {}
        self._closed = False
        self._clock = clock
        self._last_cleanup = 0.0

    def _validate_name(self, name: Any) -> str:
        cleaned = (name or "").strip() if isinstance(name, str) else ""
        if not NAME_RE.match(cleaned):
            raise ToolError(
                "invalid_argument",
                "会话名必须是 1-64 位字母、数字、点、下划线或短横线",
            )
        return cleaned

    def open(
        self,
        name: str = "default",
        readonly: bool | None = None,
        auto_dialog: str = "off",
        allow_apps: list[str] | tuple[str, ...] | str | None = None,
        deny_apps: list[str] | tuple[str, ...] | str | None = None,
        owner: str = "local",
    ) -> dict[str, Any]:
        if self._closed:
            raise ToolError("internal_error", "服务已关闭")
        name = self._validate_name(name)
        mode = (auto_dialog or "off").strip().lower()
        if mode not in AUTO_DIALOG_MODES:
            raise ToolError(
                "invalid_argument",
                f"未知 auto_dialog：{auto_dialog}",
                hint="off / accept / dismiss",
            )
        readonly_value = self.settings.readonly if readonly is None else bool(readonly)
        allow_list = (
            normalize_app_list(allow_apps)
            if allow_apps is not None
            else self.settings.allow_apps
        )
        deny_list = (
            normalize_app_list(deny_apps)
            if deny_apps is not None
            else self.settings.deny_apps
        )
        with self._lock:
            existing = self._sessions.get(name)
            if existing is not None and not existing.closed:
                info = existing.info()
                info["reused"] = True
                return info
            actor = SessionActor(
                name,
                self.settings,
                readonly=readonly_value,
                auto_dialog=mode,
                allow_apps=allow_list,
                deny_apps=deny_list,
                owner=owner,
                backend_factory=self._backend_factory,
            )
            self._sessions[name] = actor
        try:
            actor.start()
        except Exception as exc:
            with self._lock:
                self._sessions.pop(name, None)
            actor.close()
            if isinstance(exc, ToolError):
                raise
            raise ToolError(
                "backend_dead",
                f"会话 {name} 启动失败：{type(exc).__name__}: {exc}",
                hint="检查桌面后端与依赖是否正常（health）",
            ) from exc
        info = actor.info()
        info["reused"] = False
        return info

    def get(self, name: str, access: str = "read") -> SessionActor:
        cleaned = (name or "default").strip() if isinstance(name, str) else "default"
        if not NAME_RE.match(cleaned):
            raise ToolError(
                "invalid_argument",
                "会话名必须是 1-64 位字母、数字、点、下划线或短横线",
            )
        with self._lock:
            actor = self._sessions.get(cleaned)
        if actor is None or actor.closed:
            if cleaned == "default":
                self.open("default", owner="local")
                with self._lock:
                    actor = self._sessions.get("default")
            if actor is None or actor.closed:
                raise ToolError(
                    "session_not_found",
                    f"会话不存在：{cleaned}",
                    hint="先调用 session_open，或 session_list 查看现有会话",
                )
        if access == "write" and actor.readonly:
            raise ToolError(
                "forbidden",
                f"会话 {cleaned} 是只读会话，禁止修改类操作",
                hint="使用 session_open(readonly=False) 打开可写会话，或改用观察类工具",
                details={"session": cleaned, "readonly": True},
            )
        return actor

    def attach(self, name: str = "default") -> dict[str, Any]:
        cleaned = self._validate_name(name)
        with self._lock:
            actor = self._sessions.get(cleaned)
        if actor is None or actor.closed:
            raise ToolError(
                "session_not_found",
                f"会话不存在：{cleaned}",
                hint="先调用 session_open 打开会话",
            )
        return actor.info()

    def peek(self, name: str) -> SessionActor | None:
        with self._lock:
            return self._sessions.get(name)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            actors = list(self._sessions.values())
        return [actor.info() for actor in sorted(actors, key=lambda item: item.name)]

    def close(self, name: str = "default") -> dict[str, Any]:
        with self._lock:
            actor = self._sessions.get(name)
            if actor is not None:
                self._sessions.pop(name, None)
        if actor is None:
            raise ToolError(
                "session_not_found",
                f"会话不存在：{name}",
                hint="session_list 可查看现有会话",
            )
        info = actor.info()
        actor.close()
        info["closed"] = True
        return info

    def close_all(self) -> None:
        self._closed = True
        with self._lock:
            actors = list(self._sessions.values())
            self._sessions.clear()
        for actor in actors:
            try:
                actor.close()
            except Exception:
                log.warning("关闭会话 %s 失败", actor.name, exc_info=True)
