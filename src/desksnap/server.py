from __future__ import annotations

import base64
import functools
import hashlib
import inspect
import io
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent

from . import __version__, inputs
from .actions import ActionRunner
from .audit import AuditLogger, sanitize_arguments
from .config import Settings, load_settings
from .errors import ToolError
from .policy import normalize_app_list
from .sessions import RAW_NODE_LIMIT, SessionActor, SessionRegistry, empty_stats
from .snapshot import (
    diagnostics,
    public_candidate,
    query_tree,
)
from .tokens import resolve_element, resolve_window

log = logging.getLogger(__name__)

mcp = MCPServer("desksnap", version=__version__)

_settings: Settings | None = None
_registry: SessionRegistry | None = None
_audit: AuditLogger | None = None

WINDOW_REF_RE = re.compile(r"^w[1-9]\d*$")


def _get_settings() -> Settings:
    if _settings is None:
        raise ToolError("internal_error", "服务尚未初始化", hint="通过 desksnap  CLI 或测试夹具配置服务")
    return _settings


def _get_registry() -> SessionRegistry:
    if _registry is None:
        raise ToolError("internal_error", "服务尚未初始化", hint="通过 desksnap CLI 或测试夹具配置服务")
    return _registry


def _own_process_name() -> str:
    try:
        import psutil

        return psutil.Process(os.getpid()).name()
    except Exception:
        return os.path.basename(sys.executable) or "python"


def _get_window_public(window: Any, ref: str) -> dict[str, Any]:
    return window.public(ref)


# ---- audit --------------------------------------------------------------
def _record_audit(
    tool_name: str,
    arguments: dict[str, Any],
    started: float,
    result: Any,
    error: BaseException | None,
) -> None:
    if _audit is None or not _audit.enabled:
        return
    session_name = arguments.get("session") or arguments.get("name")
    ok = True
    code: str | None = None
    window: Any = None
    ref: Any = None
    partial: Any = None
    if error is not None:
        ok = False
        code = getattr(error, "code", None) or type(error).__name__
    elif isinstance(result, CallToolResult):
        structured = result.structured_content
        if isinstance(structured, dict):
            ok = bool(structured.get("ok", True))
            code = (structured.get("error") or {}).get("code")
            window = structured.get("window")
            ref = structured.get("ref")
    elif isinstance(result, dict):
        ok = bool(result.get("ok", True))
        code = (result.get("error") or {}).get("code")
        window = result.get("window")
        ref = result.get("ref")
        partial = result.get("partial")
    win_title = win_pid = win_ref = None
    if isinstance(window, dict):
        win_title = window.get("title")
        win_pid = window.get("pid")
        win_ref = window.get("ref")
    arg_ref = arguments.get("ref")
    entry = {
        "agent": "local",
        "tool": tool_name,
        "session": session_name if isinstance(session_name, str) else None,
        "args": sanitize_arguments(tool_name, arguments),
        "ok": ok,
        "error_code": code,
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        "window_title": win_title,
        "window_pid": win_pid,
        "window_ref": win_ref or (arg_ref if isinstance(arg_ref, str) else None),
        "ref": ref if isinstance(ref, str) else (arg_ref if isinstance(arg_ref, str) else None),
    }
    if partial is not None:
        entry["partial"] = bool(partial)
    try:
        _audit.record(entry)
    except Exception:
        log.warning("写入审计记录失败", exc_info=True)


def _tool(name: str | None = None, *, structured_output: bool | None = None):
    def decorator(fn):
        signature = inspect.signature(fn)
        tool_name = name or fn.__name__

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            started = time.perf_counter()
            try:
                bound = signature.bind_partial(*args, **kwargs)
                arguments = dict(bound.arguments)
            except TypeError:
                arguments = dict(kwargs)
            result: Any = None
            error: BaseException | None = None
            try:
                result = fn(*args, **kwargs)
                return result
            except BaseException as exc:  # noqa: BLE001
                error = exc
                raise
            finally:
                _record_audit(tool_name, arguments, started, result, error)

        wrapper.__signature__ = signature
        return mcp.tool(name=name, structured_output=structured_output)(wrapper)

    return decorator


# ---- error/snapshot helpers --------------------------------------------
def _attach_error_snapshot(session: Any, exc: ToolError) -> None:
    if exc.code != "stale_ref":
        return
    registry = _registry
    if registry is None:
        return
    session_name = session if isinstance(session, str) and session else "default"
    actor = registry.peek(session_name)
    if actor is None or actor.closed:
        return
    try:
        timeout = 15.0
        if _settings is not None:
            timeout = min(_settings.command_timeout, 15.0)
        outcome = actor.call(lambda: actor.capture_snapshot(), timeout=timeout)
    except Exception:
        return
    exc.details.setdefault("snapshot", outcome.digest.text)
    if outcome.window_public is not None:
        exc.details.setdefault("window", outcome.window_public)
    if outcome.diagnostics is not None:
        exc.details.setdefault("diagnostics", outcome.diagnostics)


def _guarded(
    session: Any,
    fn: Callable[[], dict[str, Any]],
    *,
    access: str = "read",
    timeout: float | None = None,
) -> dict[str, Any]:
    try:
        actor = _get_registry().get(session if isinstance(session, str) else "default", access)
        result = actor.call(fn, timeout=timeout)
        return {"ok": True, "session": actor.name, **result}
    except ToolError as exc:
        _attach_error_snapshot(session, exc)
        return exc.to_payload()
    except Exception as exc:  # noqa: BLE001
        log.exception("工具执行失败")
        return ToolError(
            "internal_error",
            f"{type(exc).__name__}: {exc}",
            hint="查看服务端日志",
        ).to_payload()


def _action(
    session: Any, run: Callable[[ActionRunner], dict[str, Any]]
) -> dict[str, Any]:
    try:
        settings = _get_settings()
        actor = _get_registry().get(session if isinstance(session, str) else "default", "write")

        def execute() -> dict[str, Any]:
            return run(ActionRunner(actor, settings))

        result = actor.call(execute)
        return {"ok": True, "session": actor.name, **result}
    except ToolError as exc:
        _attach_error_snapshot(session, exc)
        return exc.to_payload()
    except Exception as exc:  # noqa: BLE001
        log.exception("动作执行失败")
        return ToolError(
            "internal_error",
            f"{type(exc).__name__}: {exc}",
            hint="查看服务端日志",
        ).to_payload()


def _validate_snapshot_mode(mode: Any) -> str:
    value = (mode or "auto").strip().lower() if isinstance(mode, str) else ""
    if value in ("auto", "uia"):
        return value
    if value in ("vision", "hybrid"):
        raise ToolError(
            "vision_unavailable",
            f"snapshot(mode={value!r}) 尚未实现（M3 视觉兜底）",
            hint="当前版本支持 mode='auto' 或 mode='uia'",
        )
    raise ToolError(
        "invalid_argument",
        f"未知 snapshot mode：{mode!r}",
        hint="auto / uia（vision/hybrid 在 M3 提供）",
    )


def _validate_prefer(prefer: Any) -> str | None:
    if prefer is None or prefer == "":
        return None
    if prefer == "interactive":
        return "interactive"
    raise ToolError(
        "invalid_argument",
        f"未知 prefer：{prefer!r}",
        hint="可选 interactive 或省略",
    )


def _validate_optional_int(value: Any, name: str, low: int, high: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolError("invalid_argument", f"{name} 必须是 {low}..{high} 的整数")
    return value


def _reason_from_tree_error(error: str) -> str:
    if error in ("no_window", "elevation_required", "uia_unavailable", "no_uia_nodes"):
        return error
    return "no_uia_nodes"


# ---- session / self-check tools ----------------------------------------
@_tool()
def session_open(
    session: str = "default",
    readonly: bool | None = None,
    auto_dialog: str = "off",
    allow_apps: list[str] | None = None,
    deny_apps: list[str] | None = None,
) -> dict:
    """打开（或复用）一个桌面操作会话。

    Args:
        session: 会话名（1-64 位字母、数字、点、下划线或短横线），默认 default
        readonly: 是否只读会话；省略时沿用服务配置（--readonly）
        auto_dialog: 模态对话框自动处理：off（默认）/ accept / dismiss
        allow_apps: 可选应用白名单（进程名或完整 exe 路径）
        deny_apps: 可选应用黑名单（优先级高于白名单）
    """
    try:
        registry = _get_registry()
        allow = normalize_app_list(allow_apps) if allow_apps is not None else None
        deny = normalize_app_list(deny_apps) if deny_apps is not None else None
        info = registry.open(
            session,
            readonly=readonly,
            auto_dialog=auto_dialog,
            allow_apps=allow,
            deny_apps=deny,
        )
        return {"ok": True, **info}
    except ToolError as exc:
        return exc.to_payload()
    except Exception as exc:  # noqa: BLE001
        log.exception("session_open 失败")
        return ToolError("internal_error", f"{type(exc).__name__}: {exc}", hint="查看服务端日志").to_payload()


@_tool()
def session_attach(session: str = "default") -> dict:
    """附加到已存在的会话并返回会话信息。

    Args:
        session: 会话名
    """
    try:
        return {"ok": True, **_get_registry().attach(session)}
    except ToolError as exc:
        return exc.to_payload()
    except Exception as exc:  # noqa: BLE001
        log.exception("session_attach 失败")
        return ToolError("internal_error", f"{type(exc).__name__}: {exc}", hint="查看服务端日志").to_payload()


@_tool()
def session_list() -> dict:
    """列出当前所有会话（名称、只读、auto_dialog、token 统计等）。"""
    try:
        sessions = _get_registry().list()
        return {"ok": True, "sessions": sessions, "count": len(sessions)}
    except ToolError as exc:
        return exc.to_payload()
    except Exception as exc:  # noqa: BLE001
        log.exception("session_list 失败")
        return ToolError("internal_error", f"{type(exc).__name__}: {exc}", hint="查看服务端日志").to_payload()


@_tool()
def session_close(session: str = "default") -> dict:
    """关闭会话并释放其 actor worker 与后端资源。

    Args:
        session: 会话名
    """
    try:
        closed = _get_registry().close(session if isinstance(session, str) else "default")
        return {"ok": True, "closed": closed}
    except ToolError as exc:
        return exc.to_payload()
    except Exception as exc:  # noqa: BLE001
        log.exception("session_close 失败")
        return ToolError("internal_error", f"{type(exc).__name__}: {exc}", hint="查看服务端日志").to_payload()


@_tool()
def version() -> dict:
    """返回服务名称与版本号。"""
    return {"ok": True, "name": "desksnap", "version": __version__}


@_tool()
def health() -> dict:
    """自检：UIA/输入/DPI/多屏/提权/交互桌面/vision 可用性与服务配置摘要。"""
    try:
        settings = _get_settings()
        registry = _get_registry()
    except ToolError as exc:
        return exc.to_payload()
    backend_health: dict[str, Any] = {}
    try:
        actor = registry.get("default", "read")
        backend_health = actor.call(lambda: actor.backend.health())
    except Exception as exc:  # noqa: BLE001
        backend_health = {
            "uia_available": False,
            "uia_error": f"{type(exc).__name__}: {exc}",
            "backend": "unavailable",
            "input_backend": "sendinput",
            "dpi_awareness": inputs.dpi_state(),
            "elevated": inputs.is_elevated(),
            "monitors": [],
            "desktop_interactive": False,
            "vision_available": False,
            "vision_mode": "off (M3)",
        }
    payload: dict[str, Any] = {
        "ok": True,
        "name": "desksnap",
        "version": __version__,
        "sessions": len(registry.list()),
        "transport": settings.transport,
        "host": settings.host,
        "port": settings.port,
        "path": settings.path,
        "readonly_default": settings.readonly,
        "allow_coordinates": settings.allow_coordinates,
        "input_mode": settings.input_mode,
        "vision_setting": settings.vision,
        "snapshot_max_nodes": settings.snapshot_max_nodes,
        "snapshot_max_chars": settings.snapshot_max_chars,
        "settle_timeout": settings.settle_timeout,
        "command_timeout": settings.command_timeout,
        "audit_enabled": bool(_audit.enabled) if _audit is not None else False,
    }
    payload.update(backend_health)
    return payload


# ---- observation tools --------------------------------------------------
@_tool()
def desktop_info(session: str = "default") -> dict:
    """返回当前前台窗口 token、窗口数、进程/提权、显示器/DPI、输入与 UIA 状态。

    Args:
        session: 会话名
    """

    def op() -> dict[str, Any]:
        actor = _get_registry().get(session if isinstance(session, str) else "default", "read")
        backend = actor.backend
        registry = actor.registry
        actor.sync_foreground_state()
        fg = backend.foreground_window()
        fg_public = None
        if fg is not None:
            token = registry.register_window(fg)
            registry.update_window(token, fg)
            fg_public = fg.public(token.ref)
        windows = backend.list_windows(include_minimized=False)
        info = backend.health()
        return {
            "foreground": fg_public,
            "window_count": len(windows),
            "process": {
                "pid": os.getpid(),
                "name": _own_process_name(),
                "elevated": inputs.is_elevated(),
            },
            "input_backend": info.get("input_backend") or "sendinput",
            "input_mode": info.get("input_mode") or _get_settings().input_mode,
            "input_route": info.get("input_route")
            or ("message" if not info.get("desktop_interactive", True) else "sendinput"),
            "uia_available": bool(info.get("uia_available")),
            "uia_error": info.get("uia_error"),
            "vision": {
                "available": bool(info.get("vision_available", False)),
                "mode": info.get("vision_mode") or "off (M3)",
            },
            "monitors": info.get("monitors") or [],
            "dpi_awareness": info.get("dpi_awareness"),
            "desktop_interactive": bool(info.get("desktop_interactive")),
            "desktop_reason": info.get("desktop_reason"),
            "pending_dialog": actor.pending_dialog is not None,
        }

    return _guarded(session, op)


@_tool()
def window_list(session: str = "default", include_minimized: bool = False) -> dict:
    """列出顶层可见窗口：wN、标题、进程、PID、是否前台/最小化。

    Args:
        session: 会话名
        include_minimized: 是否包含最小化窗口
    """

    def op() -> dict[str, Any]:
        actor = _get_registry().get(session if isinstance(session, str) else "default", "read")
        backend = actor.backend
        registry = actor.registry
        actor.sync_foreground_state()
        windows = backend.list_windows(include_minimized=bool(include_minimized))
        items: list[dict[str, Any]] = []
        for window in windows:
            token = registry.register_window(window)
            registry.update_window(token, window)
            item = window.public(token.ref)
            if window.is_dialog:
                item["dialog"] = True
            items.append(item)
        return {"windows": items, "count": len(items)}

    return _guarded(session, op)


@_tool()
def window_focus(session: str = "default", window: str = "") -> dict:
    """聚焦窗口并等待其可操作；参数可以是 wN 或标题子串，超时返回 partial。

    Args:
        session: 会话名
        window: 窗口 token（如 w1）或标题子串
    """
    return _action(session, lambda runner: runner.window_focus(window))


@_tool()
def snapshot(
    session: str = "default",
    window: str | None = None,
    mode: str = "auto",
    prefer: str | None = None,
    max_nodes: int | None = None,
    max_chars: int | None = None,
) -> dict:
    """返回当前窗口（默认前台窗口）的语义文本快照，节点带 [eN] token，不含坐标。

    Args:
        session: 会话名
        window: 可选窗口 token（如 w1）；省略时取当前前台窗口
        mode: auto（默认，等价 uia）或 uia；vision/hybrid 在 M3 提供
        prefer: 可选 interactive（交互节点优先排序）
        max_nodes: 覆盖节点预算（1..2000）
        max_chars: 覆盖字符预算（32..200000）
    """
    try:
        mode_value = _validate_snapshot_mode(mode)
        prefer_value = _validate_prefer(prefer)
        nodes_budget = _validate_optional_int(max_nodes, "max_nodes", 1, 2000)
        chars_budget = _validate_optional_int(max_chars, "max_chars", 32, 200000)
        if window is not None and not isinstance(window, str):
            raise ToolError("invalid_argument", "window 必须是 wN 形式的字符串")
    except ToolError as exc:
        return exc.to_payload()

    def op() -> dict[str, Any]:
        actor = _get_registry().get(session if isinstance(session, str) else "default", "read")
        outcome = actor.capture_snapshot(
            window_ref=window,
            mode=mode_value,
            prefer=prefer_value,
            max_nodes=nodes_budget,
            max_chars=chars_budget,
        )
        payload: dict[str, Any] = {
            "mode": "uia",
            "requested_mode": mode_value,
            "window": outcome.window_public,
            "snapshot": outcome.digest.text,
            "stats": outcome.rendered.stats,
            "interactive_count": outcome.rendered.interactive_count,
        }
        if outcome.diagnostics is not None:
            payload["diagnostics"] = outcome.diagnostics
        return payload

    return _guarded(session, op)


@_tool()
def query(
    session: str = "default",
    text: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    class_name: str | None = None,
    window: str | None = None,
    prefer: str = "interactive",
    visible_only: bool = True,
    exact: bool = False,
    limit: int = 20,
) -> dict:
    """语义查询控件：匹配名称/值/HelpText/AutomationId，返回带 ref 与 patterns 的候选（不含坐标）。

    Args:
        session: 会话名
        text: 匹配 Name / Value(非密码) / HelpText / AutomationId 的文本
        control_type: 角色过滤（如 button / edit / listitem，大小写不敏感）
        automation_id: AutomationId 过滤
        class_name: ClassName 过滤
        window: 可选窗口 token；省略时取当前前台窗口
        prefer: interactive（默认，交互控件优先）或空
        visible_only: 只返回可见控件（默认 True）
        exact: 文本/标识符使用完整相等匹配（默认 False 为子串）
        limit: 最多返回 1..50 条
    """
    try:
        if prefer not in (None, "", "interactive"):
            raise ToolError("invalid_argument", f"未知 prefer：{prefer!r}", hint="interactive 或省略")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ToolError("invalid_argument", "limit 必须是 1..50 的整数")
        if window is not None and not isinstance(window, str):
            raise ToolError("invalid_argument", "window 必须是 wN 形式的字符串")
        for name, value in (
            ("text", text),
            ("control_type", control_type),
            ("automation_id", automation_id),
            ("class_name", class_name),
        ):
            if value is not None and not isinstance(value, str):
                raise ToolError("invalid_argument", f"{name} 必须是字符串")
    except ToolError as exc:
        return exc.to_payload()

    def op() -> dict[str, Any]:
        actor = _get_registry().get(session if isinstance(session, str) else "default", "read")
        backend = actor.backend
        registry = actor.registry
        actor.sync_foreground_state()
        if window is not None:
            token, info = resolve_window(registry, backend, window)
        else:
            info = backend.foreground_window()
            if info is None:
                return {
                    "window": None,
                    "prefer": prefer or None,
                    "limit": limit,
                    "results": [],
                    "count": 0,
                    "matched": 0,
                    "truncated": False,
                    "diagnostics": diagnostics("no_window", empty_stats(registry)),
                }
            token = registry.register_window(info)
        registry.update_window(token, info)
        result: dict[str, Any] = {
            "window": info.public(token.ref),
            "prefer": prefer or None,
            "limit": limit,
            "results": [],
            "count": 0,
            "matched": 0,
            "truncated": False,
        }
        if info.elevated:
            result["diagnostics"] = diagnostics("elevation_required", empty_stats(registry))
            return result
        if info.minimized:
            result["diagnostics"] = diagnostics("window_minimized", empty_stats(registry))
            return result
        tree = backend.get_tree(
            info.window_id,
            max_depth=24,
            raw_node_limit=RAW_NODE_LIMIT,
            include_offscreen=not bool(visible_only),
        )
        if tree.error:
            reason = _reason_from_tree_error(tree.error)
            result["diagnostics"] = diagnostics(
                reason, empty_stats(registry), tree.error_detail
            )
            return result
        matches, total = query_tree(
            tree,
            text=text,
            control_type=control_type,
            automation_id=automation_id,
            class_name=class_name,
            prefer=prefer or "",
            visible_only=bool(visible_only),
            exact=bool(exact),
            limit=limit,
        )
        candidates: list[dict[str, Any]] = []
        for node in matches:
            entry = registry.register_element(token, node)
            candidates.append(public_candidate(node, entry.ref))
        result["results"] = candidates
        result["count"] = len(candidates)
        result["matched"] = total
        result["truncated"] = total > len(candidates)
        if tree.total_nodes == 0:
            result["diagnostics"] = diagnostics("no_uia_nodes", empty_stats(registry))
        elif tree.visible_nodes == 0 and not candidates:
            result["diagnostics"] = diagnostics("all_offscreen", empty_stats(registry))
        return result

    return _guarded(session, op)


@_tool()
def element_info(session: str = "default", ref: str = "") -> dict:
    """返回节点的 rect、角色、名称、状态、可用 Pattern、祖先链与窗口 token（唯一暴露 rect 的读工具）。

    Args:
        session: 会话名
        ref: 元素 token（如 e12）
    """

    def op() -> dict[str, Any]:
        actor = _get_registry().get(session if isinstance(session, str) else "default", "read")
        backend = actor.backend
        registry = actor.registry
        actor.sync_foreground_state()
        res = resolve_element(registry, backend, ref)
        info = backend.get_window(res.window.window_id)
        if info is None:
            registry.mark_window_dead(res.window.ref, "window_closed")
            raise ToolError(
                "stale_ref",
                "元素所在窗口已关闭",
                hint="重新调用 snapshot 或 query 获取最新 ref",
                details={"ref": res.ref, "window_ref": res.window.ref, "reason": "window_closed"},
            )
        registry.update_window(res.window, info)
        state = backend.describe(res.handle)
        if state is None:
            registry.expire_element(res.ref, "not_found")
            raise ToolError(
                "stale_ref",
                f"元素已不存在：{res.ref}",
                hint="重新调用 snapshot 或 query 获取最新 ref",
                details={"ref": res.ref, "window_ref": res.window.ref, "reason": "not_found"},
            )
        ancestors = backend.ancestors(res.handle)
        value: str | None
        if state.is_password:
            value = "•••"
        elif state.value not in (None, ""):
            value = state.value if len(state.value) <= 160 else state.value[:159] + "…"
        else:
            value = None
        states: dict[str, Any] = {
            "value": value,
            "enabled": bool(state.is_enabled),
            "offscreen": bool(state.is_offscreen),
            "focused": bool(state.has_focus),
            "password": bool(state.is_password),
            "readonly": state.is_readonly,
            "required": bool(state.is_required),
            "invalid": bool(state.is_invalid),
            "checked": state.toggle_state,
            "selected": state.is_selected,
            "expanded": state.expand_state,
            "live": bool(state.live),
        }
        return {
            "ref": res.ref,
            "window": info.public(res.window.ref),
            "role": state.control_type,
            "name": state.name,
            "automation_id": state.automation_id,
            "class_name": state.class_name,
            "framework_id": state.framework_id,
            "patterns": sorted(state.patterns),
            "states": states,
            "rect": state.rect.to_dict() if state.rect is not None else None,
            "ancestors": ancestors,
            "path_depth": len(res.entry.path),
        }

    return _guarded(session, op)


@_tool()
def wait_for(
    session: str = "default",
    window_title_contains: str | None = None,
    text: str | None = None,
    ref: str | None = None,
    state: str = "visible",
    value: str | None = None,
    timeout: float = 10.0,
    poll: float = 0.2,
) -> dict:
    """等待窗口标题/文本/ref 状态/值条件成立（条件之间是 AND）；超时返回 partial:true + last_state。

    Args:
        session: 会话名
        window_title_contains: 存在标题包含该子串的可见窗口
        text: 目标窗口内存在包含该子串的可见文本/值
        ref: 元素 token
        state: visible（默认）/ enabled / gone / value
        value: state=value 时期望的精确值（需同时提供 ref）
        timeout: 超时秒数（0.05..300）
        poll: 轮询间隔秒数（0.02..5）
    """
    try:
        call_timeout = max(_get_settings().command_timeout, float(timeout) + 10)
    except Exception:
        call_timeout = None

    def op() -> dict[str, Any]:
        actor = _get_registry().get(session if isinstance(session, str) else "default", "read")
        settings = _get_settings()
        return ActionRunner(actor, settings).wait_for(
            window_title_contains=window_title_contains,
            text=text,
            ref=ref,
            state=state,
            value=value,
            timeout=timeout,
            poll=poll,
        )

    return _guarded(session, op, timeout=call_timeout)


@_tool(structured_output=False)
def screenshot(
    session: str = "default",
    window: str | None = None,
    ref: str | None = None,
    annotate_tokens: bool = False,
    format: str = "png",
    quality: int = 85,
) -> CallToolResult:
    """调试/留档截图：返回 MCP image + 产物路径 + sha256；不是主路径。

    Args:
        session: 会话名
        window: 可选窗口 token；省略时取当前前台窗口
        ref: 可选元素 token；给出时裁剪到该元素区域
        annotate_tokens: 叠加 token 标注（M3 提供，当前必须为 False）
        format: png（默认）或 jpeg
        quality: JPEG 质量 1..100
    """

    def error_result(payload: dict[str, Any]) -> CallToolResult:
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
            structured_content=payload,
            is_error=True,
        )

    try:
        if annotate_tokens:
            raise ToolError(
                "invalid_argument",
                "annotate_tokens 尚未实现（M3）",
                hint="先使用 annotate_tokens=False",
            )
        fmt_value = str(format or "png").strip().lower()
        if fmt_value == "jpg":
            fmt_value = "jpeg"
        if fmt_value not in ("png", "jpeg"):
            raise ToolError("invalid_argument", "format 必须是 png 或 jpeg")
        if isinstance(quality, bool) or not isinstance(quality, int) or not 1 <= quality <= 100:
            raise ToolError("invalid_argument", "quality 必须是 1..100 的整数")
        if window is not None and not isinstance(window, str):
            raise ToolError("invalid_argument", "window 必须是 wN 形式的字符串")
        if ref is not None and not isinstance(ref, str):
            raise ToolError("invalid_argument", "ref 必须是字符串")
        settings = _get_settings()
        actor = _get_registry().get(session if isinstance(session, str) else "default", "read")

        def op() -> tuple[bytes, dict[str, Any]]:
            backend = actor.backend
            registry = actor.registry
            registry.sync_foreground(backend.foreground_window_id())
            registry.prune_dead_windows(backend)
            win_info = None
            token = None
            if window is not None:
                token, win_info = resolve_window(registry, backend, window)
            elif ref is not None:
                res = resolve_element(registry, backend, ref)
                win_info = backend.get_window(res.window.window_id)
                if win_info is None:
                    raise ToolError("screenshot_failed", "元素所在窗口已关闭")
                token = res.window
            else:
                win_info = backend.foreground_window()
                if win_info is None:
                    raise ToolError("screenshot_failed", "当前没有可用的顶层窗口", hint="先启动或聚焦一个窗口")
                token = registry.register_window(win_info)
            registry.update_window(token, win_info)
            crop = None
            ref_value = None
            if ref is not None:
                res = resolve_element(registry, backend, ref)
                if res.window.window_id != win_info.window_id:
                    raise ToolError(
                        "invalid_argument",
                        "ref 与 window 不属于同一窗口",
                        hint="window 省略时自动使用 ref 所在窗口",
                    )
                state = backend.describe(res.handle)
                crop = backend.bounding_rect(res.handle) or (state.rect if state else None)
                ref_value = res.ref
            data = backend.screenshot(win_info.window_id)
            from PIL import Image

            image = Image.open(io.BytesIO(data))
            image.load()
            if crop is not None:
                left = max(0, crop.x - win_info.rect.x)
                top = max(0, crop.y - win_info.rect.y)
                right = min(image.width, left + max(1, crop.width))
                bottom = min(image.height, top + max(1, crop.height))
                if right > left and bottom > top:
                    image = image.crop((left, top, right, bottom))
            out_buf = io.BytesIO()
            if fmt_value == "jpeg":
                image.convert("RGB").save(out_buf, format="JPEG", quality=quality)
                mime = "image/jpeg"
            else:
                image.save(out_buf, format="PNG")
                mime = "image/png"
            out_bytes = out_buf.getvalue()
            meta: dict[str, Any] = {
                "window": win_info.public(token.ref),
                "width": image.width,
                "height": image.height,
                "format": fmt_value,
                "mime_type": mime,
                "bytes": len(out_bytes),
                "sha256": hashlib.sha256(out_bytes).hexdigest(),
                "annotated": False,
            }
            if ref_value is not None:
                meta["ref"] = ref_value
            return out_bytes, meta

        out_bytes, meta = actor.call(op)
        now = time.time()
        stamp = datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S")
        millis = int((now % 1) * 1000)
        directory = Path(settings.artifact_dir) / actor.name
        directory.mkdir(parents=True, exist_ok=True)
        extension = "jpg" if fmt_value == "jpeg" else "png"
        target = directory / f"screenshot-{stamp}-{millis:03d}.{extension}"
        target.write_bytes(out_bytes)
        meta["path"] = str(target.resolve())
        meta["ok"] = True
        meta["session"] = actor.name
        return CallToolResult(
            content=[
                ImageContent(
                    type="image",
                    data=base64.b64encode(out_bytes).decode("ascii"),
                    mimeType=str(meta["mime_type"]),
                ),
                TextContent(type="text", text=json.dumps(meta, ensure_ascii=False)),
            ],
            structured_content=meta,
        )
    except ToolError as exc:
        _attach_error_snapshot(session, exc)
        return error_result(exc.to_payload())
    except Exception as exc:  # noqa: BLE001
        log.exception("截图失败")
        return error_result(
            ToolError(
                "screenshot_failed",
                f"{type(exc).__name__}: {exc}",
                hint="查看服务端日志",
            ).to_payload()
        )


@_tool()
def form_state(session: str = "default", window: str | None = None) -> dict:
    """返回窗口内可见表单字段的 ref/角色/类型/名称/值（密码脱敏）/checked/enabled/required/valid/help/error。

    Args:
        session: 会话名
        window: 可选窗口 token；省略时取当前前台窗口
    """
    if window is not None and not isinstance(window, str):
        return ToolError("invalid_argument", "window 必须是 wN 形式的字符串").to_payload()

    def op() -> dict[str, Any]:
        actor = _get_registry().get(session if isinstance(session, str) else "default", "read")
        settings = _get_settings()
        return ActionRunner(actor, settings).form_state(window=window)

    return _guarded(session, op)


# ---- action tools -------------------------------------------------------
@_tool()
def app_launch(
    session: str = "default",
    target: str = "",
    args: list[str] | None = None,
    wait_timeout: float = 10.0,
) -> dict:
    """启动 exe / 已知应用 / http(s)/mailto 协议 URL，等待新窗口；超时返回 partial。受 allow/deny 策略限制。

    Args:
        session: 会话名
        target: 可执行文件路径或名称（如 notepad.exe、calc.exe），或协议 URL
        args: 可选命令行参数数组（不经过 shell）
        wait_timeout: 等待新窗口的秒数（0.1..120）
    """
    return _action(
        session,
        lambda runner: runner.app_launch(target, args=args, wait_timeout=wait_timeout),
    )


@_tool()
def click(
    session: str = "default",
    ref: str = "",
    button: str = "left",
    count: int = 1,
) -> dict:
    """按 token 点击控件：优先 UIA Pattern（Invoke/Toggle/SelectionItem/ExpandCollapse），失败才内部鼠标兜底。

    Args:
        session: 会话名
        ref: 快照/查询返回的元素 token，如 e12
        button: left（默认）/ right / middle
        count: 点击次数，1（默认）或 2（双击）
    """
    return _action(
        session, lambda runner: runner.click(ref, button=button, count=count)
    )


@_tool()
def fill(
    session: str = "default",
    ref: str = "",
    value: str = "",
    verify: bool = True,
) -> dict:
    """受控填充输入框：优先 ValuePattern.SetValue，失败回退键盘输入，并返回校验结果（密码值脱敏）。

    Args:
        session: 会话名
        ref: 输入控件 token，如 e15
        value: 要写入的完整文本
        verify: 是否重新读取并校验值（默认 True）；不一致返回 verified:false 而不是硬报错
    """
    return _action(
        session, lambda runner: runner.fill(ref, value, verify=verify)
    )


@_tool("type")
def type_text(
    session: str = "default",
    ref: str | None = None,
    text: str = "",
    submit: bool = False,
) -> dict:
    """真实键盘输入文本（SendInput Unicode）；ref 给出时先聚焦该控件，submit=True 时最后按 Enter。

    Args:
        session: 会话名
        ref: 可选元素 token；省略时输入到当前前台窗口的焦点控件
        text: 要输入的文本
        submit: 输入后是否按 Enter（默认 False）
    """
    return _action(
        session, lambda runner: runner.type_text(ref, text=text, submit=submit)
    )


@_tool()
def press(
    session: str = "default",
    keys: str = "",
    ref: str | None = None,
) -> dict:
    """发送按键或组合键（Enter、Tab、Escape、Ctrl+S、Alt+F4 等）；ref 给出时先聚焦该控件。

    Args:
        session: 会话名
        keys: 按键或组合键，如 Enter、Tab、Ctrl+S
        ref: 可选元素 token
    """
    return _action(session, lambda runner: runner.press(keys, ref=ref))


@_tool()
def select(
    session: str = "default",
    ref: str = "",
    option: str = "",
) -> dict:
    """选择下拉框/列表选项：优先 SelectionItem/ValuePattern，其次展开查找列表项，最后键盘回退。

    Args:
        session: 会话名
        ref: 下拉框/列表/选项的 token
        option: 选项的可见文本（大小写不敏感，精确匹配优先）
    """
    return _action(session, lambda runner: runner.select(ref, option))


@_tool()
def toggle(
    session: str = "default",
    ref: str = "",
) -> dict:
    """使用 TogglePattern 切换复选框/开关，并返回切换后的状态。

    Args:
        session: 会话名
        ref: 复选框/开关 token
    """
    return _action(session, lambda runner: runner.toggle(ref))


@_tool()
def scroll(
    session: str = "default",
    ref: str | None = None,
    direction: str = "down",
    amount: int = 600,
) -> dict:
    """滚动容器或窗口：优先 ScrollPattern，否则内部鼠标滚轮事件。

    Args:
        session: 会话名
        ref: 可选滚动容器 token；省略时滚动当前前台窗口
        direction: up / down（默认）/ left / right
        amount: 滚动量（像素语义，1..24000，默认 600）
    """
    return _action(
        session,
        lambda runner: runner.scroll(ref=ref, direction=direction, amount=amount),
    )


@_tool()
def hover(
    session: str = "default",
    ref: str = "",
) -> dict:
    """将鼠标移动到元素中心（用于触发悬停菜单/提示）。

    Args:
        session: 会话名
        ref: 元素 token
    """
    return _action(session, lambda runner: runner.hover(ref))


@_tool()
def dialog(
    session: str = "default",
    action: str = "accept",
    button_ref: str | None = None,
    text: str | None = None,
) -> dict:
    """处理模态对话框：accept（确认）或 dismiss（取消）；可指定按钮 token 或输入文本。

    Args:
        session: 会话名
        action: accept（确认）或 dismiss（取消）
        button_ref: 可选对话框按钮 token（来自 dialog_open / dialog 详情 buttons[*].ref）
        text: 可选，点击前向对话框中的文本字段输入的内容
    """
    return _action(
        session,
        lambda runner: runner.dialog(action, button_ref=button_ref, text=text),
    )


@_tool()
def click_at(
    session: str = "default",
    x: float | None = None,
    y: float | None = None,
    button: str = "left",
    count: int = 1,
) -> dict:
    """按屏幕坐标点击（逃生口，默认禁用；仅 --allow-coordinates 时可用），否则返回 policy_blocked。

    Args:
        session: 会话名
        x: 物理像素屏幕 x 坐标
        y: 物理像素屏幕 y 坐标
        button: left（默认）/ right / middle
        count: 点击次数 1 或 2
    """
    return _action(
        session,
        lambda runner: runner.click_at(x, y, button=button, count=count),  # type: ignore[arg-type]
    )


# ---- server bootstrap ---------------------------------------------------
def _build_app(settings: Settings):
    app = mcp.streamable_http_app(
        streamable_http_path=settings.path,
        host=settings.host,
    )
    return app


def main(argv: list[str] | None = None) -> None:
    global _settings, _registry, _audit

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        _settings = load_settings(argv)
    except ValueError as exc:
        raise SystemExit(f"配置错误：{exc}") from exc
    dpi = inputs.enable_dpi_awareness()
    _audit = AuditLogger(_settings.audit_dir, _settings.audit_enabled)
    _registry = SessionRegistry(_settings)
    if _settings.host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("desksnap 未启用 Bearer 鉴权，但监听了非回环地址 %s；建议仅监听 127.0.0.1", _settings.host)
    log.info(
        "desksnap 启动：transport=%s %s:%s%s（dpi=%s, readonly_default=%s, allow_coordinates=%s, audit=%s）",
        _settings.transport,
        _settings.host,
        _settings.port,
        _settings.path,
        dpi,
        _settings.readonly,
        _settings.allow_coordinates,
        "on" if _audit.enabled else "off",
    )
    try:
        if _settings.transport == "stdio":
            mcp.run(transport="stdio")
        else:
            app = _build_app(_settings)
            uvicorn.run(
                app,
                host=_settings.host,
                port=_settings.port,
                log_level="info",
            )
    finally:
        _registry.close_all()


if __name__ == "__main__":
    main()
