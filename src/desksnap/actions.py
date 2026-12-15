from __future__ import annotations

import logging
import math
import os
import re
import shutil
import subprocess
import time
from typing import Any

from . import inputs
from .backends.base import ElementDescriptor, ElementState, RawNode, TreeSnapshot, WindowInfo
from .config import Settings
from .errors import ToolError
from .policy import ensure_app_allowed
from .sessions import RAW_NODE_LIMIT, SessionActor, SnapshotOutcome, empty_stats
from .snapshot import diff_snapshots, display_name, diagnostics
from .tokens import STALE_HINT, ResolvedElement, resolve_element, resolve_window

log = logging.getLogger(__name__)

RAW_LABEL_RE = re.compile(r"\s*[\(（][A-Za-z0-9][\)）]\s*$")
PROTOCOL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
ALLOWED_PROTOCOLS = {"http", "https", "mailto"}
KNOWN_APPS = {
    "notepad": "notepad.exe",
    "notepad.exe": "notepad.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "calc.exe": "calc.exe",
    "explorer": "explorer.exe",
    "explorer.exe": "explorer.exe",
    "mspaint": "mspaint.exe",
    "paint": "mspaint.exe",
    "mspaint.exe": "mspaint.exe",
}
ACCEPT_LABELS = {
    "ok",
    "yes",
    "确定",
    "是",
    "保存",
    "save",
    "continue",
    "继续",
    "retry",
    "重试",
    "run",
    "运行",
    "打开",
    "open",
    "ignore",
    "忽略",
}
DISMISS_LABELS = {
    "cancel",
    "no",
    "取消",
    "否",
    "close",
    "关闭",
    "abort",
    "不保存",
    "don't save",
    "don’t save",
}
FORM_ROLES = {"edit", "document", "combobox", "checkbox", "radiobutton", "slider", "spinner"}
ITEM_ROLES = {"listitem", "menuitem", "radiobutton", "tabitem", "treeitem", "dataitem"}
ERROR_KEYWORDS = ("error", "invalid", "required", "错误", "无效", "必填", "失败", "不能为空")


def _label_key(name: str) -> str:
    cleaned = (name or "").replace("&", "")
    cleaned = RAW_LABEL_RE.sub("", cleaned)
    return cleaned.strip().casefold()


def _normalize_newlines(text: str | None) -> str | None:
    if text is None:
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def pattern_priority(role: str, patterns: set[str]) -> list[str]:
    if role == "checkbox":
        order = ["toggle", "invoke", "legacy"]
    elif role in ("radiobutton", "tabitem", "listitem", "dataitem"):
        order = ["selectionitem", "invoke", "toggle", "legacy"]
    elif role == "treeitem":
        order = ["selectionitem", "expandcollapse", "invoke", "legacy"]
    elif role == "menuitem":
        order = ["invoke", "expandcollapse", "selectionitem", "legacy"]
    elif role == "combobox":
        order = ["expandcollapse", "invoke", "legacy"]
    else:
        order = ["invoke", "toggle", "selectionitem", "expandcollapse", "legacy"]
    return [name for name in order if name in patterns]


class ActionRunner:
    """Token-first action pipeline with settle/diff observation (actor thread only)."""

    def __init__(self, actor: SessionActor, settings: Settings) -> None:
        self.actor = actor
        self.settings = settings
        self.backend = actor.backend
        self.registry = actor.registry
        self.auto_dialog = actor.auto_dialog
        self._interactive_desktop = bool(self.backend.desktop_interactive())
        self._message_input = bool(self.backend.use_message_input())

    # ---- shared helpers -------------------------------------------------
    def _sync_foreground(self) -> None:
        self.actor.sync_foreground_state()

    @staticmethod
    def _desktop_hint() -> str:
        try:
            state = inputs.desktop_state()
            reason = state.get("reason") or "RDP 断开/锁屏"
        except Exception:
            reason = "RDP 断开/锁屏"
        return (
            f"当前无交互式桌面（{reason}）：无法真正切换前台；"
            "UIA Pattern 动作仍可执行，键鼠兜底改用窗口消息（需要控件 HWND）；"
            "UWP 应用可能被挂起"
        )

    def _not_focusable(self, message: str, *, ref: str | None = None, hint: str | None = None) -> ToolError:
        details: dict[str, Any] = {"reason": "not_focusable"}
        if ref is not None:
            details["ref"] = ref
        return ToolError(
            "not_actionable",
            message,
            hint=hint
            or "改用 UIA Pattern（fill/click/toggle/select 等）；无 HWND 的控件（WPF/UWP/自绘）需要交互式桌面",
            details=details,
        )

    def _visible_window_ids(self) -> set[int]:
        return {w.window_id for w in self.backend.list_windows(include_minimized=False)}

    def _clear_pending_dialog(self) -> None:
        self.actor.pending_dialog = None
        self.actor.pending_dialog_window = None
        self.actor.pending_dialog_hwnd = None

    def _ensure_dialog_free(self) -> None:
        if self.actor.pending_dialog is None:
            return
        hwnd = self.actor.pending_dialog_hwnd
        alive = False
        if hwnd:
            ids = self._visible_window_ids()
            if hwnd in ids and self.backend.get_window(hwnd) is not None:
                alive = True
        if alive:
            raise ToolError(
                "dialog_open",
                "当前有未处理的模态对话框",
                hint="先调用 dialog(action='accept'|'dismiss'[, button_ref=...]) 处理对话框",
                details={"dialog": self.actor.pending_dialog},
            )
        self._clear_pending_dialog()

    def _policy_for_window(self, info: WindowInfo) -> None:
        if info.elevated:
            raise ToolError(
                "elevation_required",
                f"目标窗口（{info.process}）以更高权限运行，无法读取或操作",
                hint="以管理员身份运行 desksnap，或操作非提权窗口",
                details={"process": info.process, "pid": info.pid},
            )
        ensure_app_allowed(
            info.process, info.exe_path, self.actor.allow_apps, self.actor.deny_apps
        )

    def _target_window(self) -> tuple[WindowInfo, Any]:
        info = self.backend.foreground_window()
        if info is None:
            raise ToolError(
                "window_not_found",
                "当前没有可用的前台窗口",
                hint="先调用 window_list / window_focus 选择一个窗口",
            )
        self._policy_for_window(info)
        token = self.registry.register_window(info)
        self.registry.update_window(token, info)
        return info, token

    def _resolve_ref_for_action(
        self, ref: str, *, require_enabled: bool = True
    ) -> tuple[ResolvedElement, WindowInfo, ElementState]:
        res = resolve_element(self.registry, self.backend, ref)
        info = self.backend.get_window(res.window.window_id)
        if info is None:
            self.registry.mark_window_dead(res.window.ref, "window_closed")
            raise ToolError(
                "stale_ref",
                "元素所在窗口已关闭",
                hint=STALE_HINT,
                details={"ref": res.ref, "window_ref": res.window.ref, "reason": "window_closed"},
            )
        self.registry.update_window(res.window, info)
        self._policy_for_window(info)
        state = self.backend.describe(res.handle)
        if state is None:
            self.registry.expire_element(res.ref, "not_found")
            raise ToolError(
                "stale_ref",
                f"元素已不存在：{res.ref}",
                hint=STALE_HINT,
                details={"ref": res.ref, "window_ref": res.window.ref, "reason": "not_found"},
            )
        if info.minimized:
            raise ToolError(
                "not_actionable",
                "目标窗口已最小化",
                hint="先调用 window_focus 恢复窗口",
                details={"ref": res.ref, "reason": "offscreen", "window_ref": res.window.ref},
            )
        if require_enabled and not state.is_enabled:
            raise ToolError(
                "not_actionable",
                f"元素已禁用：{res.ref}（{display_name_from_state(state)}）",
                hint="等待控件启用后再操作",
                details={"ref": res.ref, "reason": "disabled"},
            )
        if state.is_offscreen or (state.rect is not None and state.rect.empty):
            raise ToolError(
                "not_actionable",
                f"元素不可见：{res.ref}（{display_name_from_state(state)}）",
                hint="先 window_focus 恢复窗口，或滚动使其可见",
                details={"ref": res.ref, "reason": "offscreen"},
            )
        return res, info, state

    def _focus_window_for_input(self, info: WindowInfo) -> None:
        if self.backend.foreground_window_id() == info.window_id:
            return
        if not self.backend.focus_window(info.window_id):
            raise ToolError(
                "focus_failed",
                f"无法将窗口（{info.title or info.process}）切到前台",
                hint="确认桌面已解锁/未断开，且目标窗口没有以更高权限运行",
                details={"title": info.title, "app": info.process, "pid": info.pid},
            )
        time.sleep(0.05)

    def _focus_for_keyboard(
        self, res: ResolvedElement, info: WindowInfo, state: ElementState
    ) -> None:
        with self.backend.input_guard():
            self._focus_window_for_input(info)
            self.backend.wait_input_idle(info.window_id, 300)
            if not self.backend.set_focus(res.handle):
                rect = self.backend.bounding_rect(res.handle) or state.rect
                if rect is None or rect.empty:
                    raise ToolError(
                        "not_actionable",
                        f"无法聚焦元素：{res.ref}",
                        hint="先 window_focus 恢复窗口后再试",
                        details={"ref": res.ref, "reason": "not_focusable"},
                    )
                cx, cy = rect.center
                self.backend.click_point(cx, cy, "left", 1)
            time.sleep(0.05)

    # ---- click pipeline -------------------------------------------------
    def _pattern_click(
        self, res: ResolvedElement, info: WindowInfo, state: ElementState
    ) -> dict[str, Any]:
        patterns = set(state.patterns)
        for pattern in pattern_priority(state.control_type, patterns):
            try:
                if pattern in ("invoke", "legacy"):
                    job = self.backend.begin_invoke(
                        res.handle,
                        window_id=info.window_id,
                        runtime_id=res.entry.runtime_id,
                        path=res.entry.path,
                        framework_id=state.framework_id,
                        class_name=state.class_name,
                        action=("legacy" if pattern == "legacy" else "invoke"),
                        descriptor=ElementDescriptor(
                            process_id=info.pid,
                            control_type=state.control_type,
                            automation_id=state.automation_id,
                            class_name=state.class_name,
                            name=state.name,
                            framework_id=state.framework_id,
                        ),
                        control_type=state.control_type,
                        name=state.name,
                        automation_id=state.automation_id,
                    )
                    if job.status == "error":
                        log.debug("InvokePattern 失败，尝试回退：%s", job.error)
                        continue
                    return {"via": "invoke", "job": job if job.status == "pending" else None}
                if pattern == "toggle":
                    self.backend.toggle(res.handle)
                    return {"via": "toggle", "job": None}
                if pattern == "selectionitem":
                    if self.backend.select_item(res.handle):
                        return {"via": "selection", "job": None}
                    continue
                if pattern == "expandcollapse":
                    self.backend.expand_collapse(res.handle, expand=None)
                    return {"via": "toggle", "job": None}
            except ToolError as exc:
                if exc.code in ("elevation_required", "invalid_argument"):
                    raise
                log.debug("Pattern %s 失败，回退鼠标：%s", pattern, exc)
                break
            except Exception as exc:  # noqa: BLE001
                log.debug("Pattern %s 异常，回退鼠标：%s", pattern, exc)
                break
        return {"via": None, "job": None}

    def _mouse_click_element(
        self,
        res: ResolvedElement,
        info: WindowInfo,
        state: ElementState,
        button: str,
        count: int,
        *,
        scroll_first: bool = True,
    ) -> dict[str, Any]:
        if scroll_first:
            try:
                if "scrollitem" in set(state.patterns) and not state.is_offscreen:
                    self.backend.scroll_into_view(res.handle)
            except Exception:
                pass
        if self._message_input:
            # 无交互桌面或显式 message 模式：不抢焦点，直接向控件 HWND 投递鼠标消息
            if self.backend.message_click(res.handle, button, count):
                return {"via": "message", "job": None}
            raise self._not_focusable(
                f"当前缺少物理输入，且元素没有可用于窗口消息点击的句柄：{res.ref}（角色 {state.control_type}）",
                ref=res.ref,
            )
        with self.backend.input_guard():
            self._focus_window_for_input(info)
            self.backend.wait_input_idle(info.window_id, 200)
            rect = self.backend.bounding_rect(res.handle) or state.rect
            if rect is None or rect.empty:
                raise ToolError(
                    "not_actionable",
                    f"元素没有可点击区域：{res.ref}",
                    hint="先 window_focus 恢复窗口，或滚动使其可见",
                    details={"ref": res.ref, "reason": "offscreen"},
                )
            cx, cy = rect.center
            self.backend.click_point(cx, cy, button, count)
        return {"via": "mouse", "job": None}

    def _perform_click(
        self,
        res: ResolvedElement,
        info: WindowInfo,
        state: ElementState,
        button: str,
        count: int,
    ) -> dict[str, Any]:
        if button == "left" and count == 1:
            outcome = self._pattern_click(res, info, state)
            if outcome["via"] is not None:
                return outcome
        return self._mouse_click_element(res, info, state, button, count)

    # ---- dialog helpers -------------------------------------------------
    def _build_dialog_info(self, dlg: WindowInfo) -> dict[str, Any]:
        deadline = time.monotonic() + 1.2
        info = dlg
        tree: TreeSnapshot | None = None
        while True:
            fresh = self.backend.get_window(dlg.window_id)
            if fresh is not None:
                info = fresh
            tree = self.backend.get_tree(
                info.window_id, max_depth=24, raw_node_limit=RAW_NODE_LIMIT
            )
            if tree.error is None and tree.root is not None and tree.visible_nodes > 0:
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.15)
        token = self.registry.register_window(info)
        self.registry.update_window(token, info)
        outcome = self.actor.capture_snapshot(window_ref=token.ref)
        buttons: list[dict[str, str]] = []
        texts: list[str] = []
        roles_seen: set[str] = set()
        message_box_like = True
        if tree.root is not None:
            for child in tree.root.children:
                for node in child.walk():
                    roles_seen.add(node.control_type)
                    if node.control_type in ("edit", "combobox", "list", "listitem", "tree", "datagrid"):
                        message_box_like = False
                    if node.control_type == "button":
                        name = display_name(node).strip()
                        if name and node.is_enabled and len(buttons) < 12:
                            entry = self.registry.register_element(token, node)
                            buttons.append({"ref": entry.ref, "name": _truncate(name, 80)})
                    elif node.control_type == "text":
                        text = display_name(node).strip()
                        if text:
                            texts.append(text)
        message = _truncate(" ".join(texts).strip(), 500)
        if message_box_like and not buttons and info.class_name not in ("#32770", "TaskDialog", "TaskDialogIndirect"):
            dialog_type = "dialog"
        elif message_box_like and len(buttons) <= 4:
            dialog_type = "message_box"
        else:
            dialog_type = "dialog"
        info_dict = {
            "type": dialog_type,
            "window_ref": token.ref,
            "title": info.title,
            "app": info.process,
            "pid": info.pid,
            "message": message,
            "buttons": buttons,
            "snapshot": outcome.digest.text,
        }
        self.actor.pending_dialog = info_dict
        self.actor.pending_dialog_window = token.ref
        self.actor.pending_dialog_hwnd = info.window_id
        return {
            "info": info_dict,
            "window": info,
            "window_ref": token.ref,
            "window_id": info.window_id,
        }

    @staticmethod
    def _choose_button(buttons: list[dict[str, str]], action: str) -> dict[str, str] | None:
        if not buttons:
            return None
        labels = ACCEPT_LABELS if action == "accept" else DISMISS_LABELS
        for button in buttons:
            if _label_key(button["name"]) in labels:
                return button
        for button in buttons:
            key = _label_key(button["name"])
            for label in labels:
                if key.startswith(label) or label.startswith(key):
                    if key:
                        return button
        if action == "dismiss":
            return buttons[-1] if len(buttons) >= 2 else buttons[0]
        return buttons[0]

    def _wait_dialog_closed(
        self, dialog_hwnd: int, job: Any, timeout: float | None = None
    ) -> bool:
        limit = max(4.0, self.settings.settle_timeout) if timeout is None else timeout
        deadline = time.monotonic() + limit
        while True:
            if job is not None and job.status == "pending":
                status = self.backend.poll_invoke(job)
                if status == "error":
                    raise ToolError(
                        "action_failed",
                        f"对话框按钮调用失败：{job.error or '未知错误'}",
                        hint="重新 snapshot 查看对话框状态，必要时再次调用 dialog",
                    )
                if status == "done":
                    job = None
            ids = {w.window_id for w in self.backend.list_windows(include_minimized=False)}
            if dialog_hwnd not in ids:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.06)

    def _enter_dialog_text(self, dialog: dict[str, Any], text: str) -> None:
        tree = self.actor.tree_for_window(dialog["window_id"])
        target_node: RawNode | None = None
        if tree.root is not None:
            for child in tree.root.children:
                for node in child.walk():
                    if node.control_type in ("edit", "document") and "value" in node.patterns:
                        target_node = node
                        break
                if target_node is not None:
                    break
        if target_node is None or target_node.handle is None:
            raise ToolError(
                "action_failed",
                "对话框中没有可输入文本的字段",
                hint="去掉 text 参数，或确认对话框类型",
                details={"dialog": dialog["info"]},
            )
        wrote = False
        if "value" in target_node.patterns and target_node.is_readonly is not True:
            wrote = self.backend.set_value(target_node.handle, text)
        if not wrote and self._message_input:
            wrote = self.backend.message_set_value(target_node.handle, text)
            if not wrote:
                raise self._not_focusable(
                    "对话框文本字段不支持 UIA ValuePattern 或窗口消息写入",
                    hint="去掉 text 参数，或保持交互式桌面后重试",
                )
        if not wrote:
            info = dialog["window"]
            with self.backend.input_guard():
                self._focus_window_for_input(info)
                if not self.backend.set_focus(target_node.handle):
                    rect = target_node.rect
                    if rect is not None and not rect.empty:
                        cx, cy = rect.center
                        self.backend.click_point(cx, cy, "left", 1)
                self.backend.press_keys("Ctrl+A")
                if text:
                    self.backend.type_text(text)
                else:
                    self.backend.press_keys("Delete")

    def _handle_dialog(
        self,
        dialog: dict[str, Any],
        action: str,
        button_ref: str | None,
        text: str | None,
    ) -> dict[str, Any]:
        buttons = dialog["info"].get("buttons") or []
        name = ""
        if button_ref:
            target_ref = button_ref.strip()
            for button in buttons:
                if button["ref"] == target_ref:
                    name = button["name"]
                    break
        else:
            chosen = self._choose_button(buttons, action)
            if chosen is None:
                raise ToolError(
                    "action_failed",
                    "对话框未发现可点击按钮",
                    hint="先 snapshot 查看对话框内容",
                    details={"dialog": dialog["info"]},
                )
            target_ref = chosen["ref"]
            name = chosen["name"]
        res, info, state = self._resolve_ref_for_action(target_ref)
        if res.window.ref != dialog["window_ref"]:
            raise ToolError(
                "invalid_argument",
                f"button_ref 不属于当前对话框：{target_ref}",
                hint="使用 dialog 详情中的 buttons[*].ref",
                details={"ref": target_ref, "dialog_window_ref": dialog["window_ref"]},
            )
        if text:
            self._enter_dialog_text(dialog, text)
        click_result = self._perform_click(res, info, state, "left", 1)
        job = click_result.get("job")
        try:
            closed = self._wait_dialog_closed(dialog["window_id"], job)
        finally:
            if job is not None:
                self.backend.end_invoke(job)
        if self.actor.pending_dialog_hwnd == dialog["window_id"]:
            self._clear_pending_dialog()
        if not closed:
            raise ToolError(
                "action_failed",
                "已点击对话框按钮，但对话框仍未关闭",
                hint="重新 snapshot 查看对话框状态，必要时再次调用 dialog",
                details={"dialog": dialog["info"]},
            )
        return {
            "action": action,
            "button": name,
            "button_ref": target_ref,
            "via": click_result["via"],
            "dialog_closed": True,
            "text_len": len(text) if text else 0,
        }

    # ---- settle / observation -------------------------------------------
    def _settle_loop(
        self,
        before_window_ids: set[int],
        deadline: float,
        *,
        job: Any = None,
        quiet: float | None = None,
        poll: float = 0.10,
        target_window_id: int | None = None,
        before_fg_hwnd: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        quiet_value = self.settings.settle_quiet if quiet is None else quiet
        start = time.monotonic()
        prev: str | None = None
        stable_since: float | None = None
        timed_out = False
        dialog: dict[str, Any] | None = None
        while True:
            if job is not None and job.status == "pending":
                status = self.backend.poll_invoke(job)
                if status == "done":
                    job = None
                    prev = None
                    stable_since = None
                elif status == "error":
                    raise ToolError(
                        "action_failed",
                        f"InvokePattern 调用失败：{job.error or '未知错误'}",
                        hint="控件状态可能已变化，重新 snapshot 后再试",
                    )
            windows = self.backend.list_windows(include_minimized=False)
            new_dialogs = [
                w for w in windows if w.window_id not in before_window_ids and w.is_dialog
            ]
            if new_dialogs:
                dialog = self._build_dialog_info(new_dialogs[0])
                break
            if job is None or job.status != "pending":
                observe_id = target_window_id
                if self._interactive_desktop and before_fg_hwnd is not None:
                    current_fg = self.backend.foreground_window_id()
                    if current_fg is not None and current_fg != before_fg_hwnd:
                        # 交互桌面下动作切到新前台窗口（新窗口/切窗）：等待新前台稳定
                        observe_id = None
                digest, _ = self.actor.observe_digest(observe_id)
                now = time.monotonic()
                if digest != prev:
                    prev = digest
                    stable_since = now
                elif stable_since is not None and now - stable_since >= quiet_value:
                    break
            now = time.monotonic()
            if now >= deadline:
                timed_out = True
                break
            time.sleep(min(poll, max(0.02, deadline - now)))
        elapsed_ms = round((time.monotonic() - start) * 1000, 1)
        settle = {
            "timed_out": timed_out,
            "elapsed_ms": elapsed_ms,
            "stable": not timed_out and dialog is None,
        }
        return settle, dialog

    def _new_windows_public(self, before_ids: set[int]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            for window in self.backend.list_windows(include_minimized=False):
                if window.window_id in before_ids:
                    continue
                out.append({"title": window.title, "app": window.process, "pid": window.pid})
                if len(out) >= 10:
                    break
        except Exception:
            return out
        return out

    def _finish_action(
        self,
        before: SnapshotOutcome,
        before_window_ids: set[int],
        *,
        action_name: str,
        base_result: dict[str, Any],
        job: Any = None,
        settle_timeout: float | None = None,
    ) -> dict[str, Any]:
        timeout = float(
            self.settings.settle_timeout if settle_timeout is None else settle_timeout
        )
        deadline = time.monotonic() + max(0.05, timeout)
        if before.window is not None:
            try:
                self.backend.wait_input_idle(
                    before.window.window_id, timeout_ms=min(1000, int(max(0.05, timeout) * 1000))
                )
            except Exception:
                pass
        settle = {"timed_out": False, "elapsed_ms": 0.0, "stable": True}
        handled_dialogs: list[dict[str, Any]] = []
        settle_window_id = (
            before.window.window_id if before.window is not None else None
        )
        try:
            while True:
                settle, dialog = self._settle_loop(
                    before_window_ids,
                    deadline,
                    job=job,
                    target_window_id=settle_window_id,
                    before_fg_hwnd=before.foreground_hwnd,
                )
                if dialog is None:
                    break
                if self.auto_dialog == "off":
                    raise ToolError(
                        "dialog_open",
                        "操作触发了模态对话框，需要显式处理",
                        hint="调用 dialog(action='accept'|'dismiss'[, button_ref=...]) 处理对话框",
                        details={"dialog": dialog["info"], "action": action_name},
                    )
                if len(handled_dialogs) >= 3:
                    raise ToolError(
                        "dialog_open",
                        "连续出现多个模态对话框，已停止自动处理",
                        hint="调用 dialog 手动处理当前对话框",
                        details={"dialog": dialog["info"]},
                    )
                dialog_action = self._handle_dialog(dialog, self.auto_dialog, None, None)
                handled_dialogs.append({"dialog": dialog["info"], "dialog_action": dialog_action})
                deadline = time.monotonic() + max(0.05, timeout)
        finally:
            if job is not None and job.status == "pending":
                self.backend.end_invoke(job)

        self._sync_foreground()
        # 观测窗口：前台发生变化（切窗/新窗口/自动对话框关闭回主窗）时跟随前台；
        # 否则继续观测动作前的目标窗口（无交互桌面、message 输入、后台 Pattern 动作）。
        current_fg = (
            self.backend.foreground_window_id() if self._interactive_desktop else None
        )
        before_fg = before.foreground_hwnd
        switched_fg = bool(
            self._interactive_desktop
            and current_fg is not None
            and (before_fg is None or current_fg != before_fg)
        )
        if switched_fg:
            after = self.actor.capture_snapshot()
        elif (
            before.window is not None
            and before.window_token is not None
            and self.backend.is_window_alive(before.window.window_id)
        ):
            after = self.actor.capture_snapshot(window_ref=before.window_token.ref)
        else:
            after = self.actor.capture_snapshot()
        diff = diff_snapshots(before.digest, after.digest)
        switched = before.digest.window_ref != after.digest.window_ref
        new_windows = self._new_windows_public(before_window_ids)
        full = bool(
            switched
            or new_windows
            or diff["change_ratio"] > 0.5
            or before.digest.window_ref is None
        )
        payload: dict[str, Any] = {
            "action": action_name,
            **base_result,
            "window": after.window_public,
            "changed": bool(diff["changed"]),
            "diff": {key: value for key, value in diff.items() if key != "changed"},
            "settle": settle,
            "partial": bool(settle.get("timed_out")),
        }
        if handled_dialogs:
            last = handled_dialogs[-1]
            payload["dialog"] = last["dialog"]
            payload["dialog_action"] = last["dialog_action"]
            payload["dialogs"] = handled_dialogs
        if new_windows:
            payload["new_windows"] = new_windows
        if after.diagnostics:
            payload["diagnostics"] = after.diagnostics
        if full:
            payload["snapshot"] = after.digest.text
            payload["interactive_count"] = after.rendered.interactive_count
            payload["stats"] = after.rendered.stats
        return payload

    # ---- actions --------------------------------------------------------
    def window_focus(self, target: str) -> dict[str, Any]:
        if not isinstance(target, str) or not target.strip():
            raise ToolError("invalid_argument", "window 不能为空", hint="提供 wN 或标题子串")
        target = target.strip()
        self._sync_foreground()
        if re.match(r"^w[1-9]\d*$", target):
            token, info = resolve_window(self.registry, self.backend, target)
        elif target.startswith("w") and target[1:].isdigit():
            raise ToolError(
                "invalid_argument",
                f"窗口 token 格式非法：{target}",
                hint="窗口 token 形如 w1；也可传标题子串",
            )
        else:
            needle = target.casefold()
            windows = self.backend.list_windows(include_minimized=True)
            matched = [w for w in windows if needle in (w.title or "").casefold()]
            if not matched:
                raise ToolError(
                    "window_not_found",
                    f"未找到标题包含「{target}」的窗口",
                    hint="调用 window_list 查看可用窗口 token 与标题",
                    details={"query": target},
                )
            exact = [w for w in matched if (w.title or "").casefold() == needle]
            info = (exact or matched)[0]
            token = self.registry.register_window(info)
        self._policy_for_window(info)
        start = time.monotonic()
        if not self._interactive_desktop:
            # 无交互式桌面：不做真实前台切换，返回逻辑选中结果；旧 token 不因前台变化失效
            fresh = self.backend.get_window(info.window_id)
            if fresh is not None:
                info = fresh
                self.registry.update_window(token, info)
            return {
                "window": info.public(token.ref),
                "focused": False,
                "partial": True,
                "headless": True,
                "elapsed_ms": round((time.monotonic() - start) * 1000, 1),
                "hint": self._desktop_hint(),
            }
        focus_ok = False
        try:
            focus_ok = bool(self.backend.focus_window(info.window_id))
        except ToolError:
            raise
        if focus_ok:
            self.backend.wait_input_idle(info.window_id, 500)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if self.backend.foreground_window_id() == info.window_id:
                    break
                time.sleep(0.05)
        fresh = self.backend.get_window(info.window_id)
        if fresh is not None:
            info = fresh
            self.registry.update_window(token, info)
        self._sync_foreground()
        focused = bool(
            self.backend.foreground_window_id() == info.window_id and not info.minimized
        )
        result: dict[str, Any] = {
            "window": info.public(token.ref),
            "focused": focused,
            "partial": not focused,
            "elapsed_ms": round((time.monotonic() - start) * 1000, 1),
        }
        if not focused:
            result["hint"] = (
                "窗口未能切到前台（" + self._desktop_hint() + "）"
                if self._interactive_desktop
                else self._desktop_hint()
            )
        return result

    def click(self, ref: str, button: str = "left", count: int = 1) -> dict[str, Any]:
        if button not in ("left", "right", "middle"):
            raise ToolError("invalid_argument", f"不支持的鼠标键：{button}", hint="left / right / middle")
        if isinstance(count, bool) or not isinstance(count, int) or count not in (1, 2):
            raise ToolError("invalid_argument", "count 必须是 1 或 2", hint="1=单击，2=双击")
        self._ensure_dialog_free()
        self._sync_foreground()
        res, info, state = self._resolve_ref_for_action(ref)
        before = self.actor.capture_snapshot(window_ref=res.window.ref)
        before_ids = self._visible_window_ids()
        outcome = self._perform_click(res, info, state, button, count)
        base = {"ref": res.ref, "via": outcome["via"]}
        return self._finish_action(
            before,
            before_ids,
            action_name="click",
            base_result=base,
            job=outcome.get("job"),
        )

    def fill(self, ref: str, value: str, verify: bool = True) -> dict[str, Any]:
        if not isinstance(ref, str) or not ref.strip():
            raise ToolError("invalid_argument", "ref 不能为空")
        if not isinstance(value, str):
            raise ToolError("invalid_argument", "value 必须是字符串")
        if len(value) > 10000:
            raise ToolError("invalid_argument", "value 过长（最多 10000 字符）")
        self._ensure_dialog_free()
        self._sync_foreground()
        res, info, state = self._resolve_ref_for_action(ref)
        patterns = set(state.patterns)
        if state.is_readonly is True:
            raise ToolError(
                "not_actionable",
                f"元素是只读的，无法填充：{res.ref}",
                hint="选择可编辑控件，或先切换到编辑状态",
                details={"ref": res.ref, "reason": "readonly"},
            )
        editable = (
            ("value" in patterns and state.is_readonly is not True)
            or state.control_type in ("edit", "document")
            or ("text" in patterns and state.control_type == "document")
        )
        if not editable:
            raise ToolError(
                "unsupported_action",
                f"元素不可编辑（角色：{state.control_type}）",
                hint="fill 只支持 edit/document 等可编辑控件",
                details={"ref": res.ref, "role": state.control_type},
            )
        before = self.actor.capture_snapshot(window_ref=res.window.ref)
        before_ids = self._visible_window_ids()
        via: str | None = None
        if "value" in patterns and state.is_readonly is not True:
            try:
                if self.backend.set_value(res.handle, value):
                    via = "value"
            except Exception:
                via = None
        if via is None:
            if self._message_input:
                if not self.backend.message_set_value(res.handle, value):
                    raise self._not_focusable(
                        f"元素不支持 ValuePattern，且没有可用于窗口消息写入的编辑控件句柄：{res.ref}",
                        ref=res.ref,
                        hint="改用支持 ValuePattern 的控件，或保持交互式桌面；无 HWND 的 WPF/UWP 控件无法接收 WM_SETTEXT",
                    )
                via = "message"
            else:
                self._focus_for_keyboard(res, info, state)
                with self.backend.input_guard():
                    self.backend.press_keys("Ctrl+A")
                    time.sleep(0.03)
                    if value == "":
                        self.backend.press_keys("Delete")
                    else:
                        self.backend.type_text(value)
                via = "keyboard"
        actual: str | None = None
        if verify:
            try:
                actual = self.backend.get_value(res.handle)
            except Exception:
                actual = None
        verified: bool | None = None
        verify_hint: str | None = None
        if verify:
            if actual is None:
                verified = False
                verify_hint = "无法读取控件当前值（ValuePattern/TextPattern 不可用）；可重新 snapshot 或 element_info 确认"
            else:
                verified = _normalize_newlines(actual) == _normalize_newlines(value)
                if not verified:
                    verify_hint = "写入值与期望值不一致：控件可能对输入做了格式化/截断，可重新 snapshot 确认"
        validation_message: str | None = None
        try:
            fresh_state = self.backend.describe(res.handle)
        except Exception:
            fresh_state = None
        if fresh_state is not None:
            if fresh_state.is_invalid:
                validation_message = (
                    fresh_state.item_status.strip()
                    or fresh_state.help_text.strip()
                    or "控件报告输入无效"
                )[:200]
            elif fresh_state.item_status.strip():
                validation_message = fresh_state.item_status.strip()[:200]
        form_error: str | None = None
        if verify and not verified:
            form_error = self._find_form_error(info)
        value_len = len(actual) if actual is not None else len(value)
        if state.is_password:
            returned_value = "•••"
        else:
            returned_value = _truncate(actual if actual is not None else value, 200)
        base: dict[str, Any] = {
            "ref": res.ref,
            "via": via,
            "value": returned_value,
            "value_len": value_len,
            "verified": verified,
            "validation_message": validation_message,
            "form_error": form_error,
        }
        if verify_hint:
            base["verify_hint"] = verify_hint
        return self._finish_action(
            before, before_ids, action_name="fill", base_result=base
        )

    def _find_form_error(self, info: WindowInfo) -> str | None:
        try:
            tree = self.actor.tree_for_window(info.window_id)
        except Exception:
            return None
        if tree.root is None or tree.error:
            return None
        for child in tree.root.children:
            for node in child.walk():
                if node.control_type != "text":
                    continue
                name = display_name(node).strip()
                if not name:
                    continue
                lowered = name.casefold()
                if any(keyword in lowered for keyword in ERROR_KEYWORDS):
                    return _truncate(name, 160)
        return None

    def type_text(
        self,
        ref: str | None = None,
        text: str = "",
        submit: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(text, str):
            raise ToolError("invalid_argument", "text 必须是字符串")
        if len(text) > 10000:
            raise ToolError("invalid_argument", "text 过长（最多 10000 字符）")
        if not text and not submit:
            raise ToolError("invalid_argument", "text 与 submit 不能同时为空")
        self._ensure_dialog_free()
        self._sync_foreground()
        res: ResolvedElement | None = None
        if ref is not None:
            res, info, state = self._resolve_ref_for_action(ref)
            target_ref = res.window.ref
        elif self._message_input:
            raise self._not_focusable(
                "当前无交互式桌面/使用窗口消息输入，type 需要提供 ref 才能定位目标控件",
                hint="提供 ref 参数，或改用 fill(ref=...)/UIA Pattern 动作；type(ref=None) 依赖前台焦点控件",
            )
        else:
            info, token = self._target_window()
            target_ref = token.ref
        before = self.actor.capture_snapshot(window_ref=target_ref)
        before_ids = self._visible_window_ids()
        if res is not None and self._message_input:
            if text and not self.backend.message_type(res.handle, text):
                raise self._not_focusable(
                    f"元素没有可用于窗口消息文本输入的句柄或不支持文本输入：{res.ref}（角色 {state.control_type}）",
                    ref=res.ref,
                    hint="改用 fill(ref=...)（ValuePattern）或保持交互式桌面；无 HWND 的 WPF/UWP 控件无法接收窗口消息",
                )
            if submit and not self.backend.message_press(res.handle, "Enter"):
                raise self._not_focusable(
                    f"元素没有可用于窗口消息按键的句柄：{res.ref}",
                    ref=res.ref,
                    hint="保持交互式桌面，或改用 click/fill 等 Pattern 动作",
                )
            via = "message"
        else:
            if res is not None:
                self._focus_for_keyboard(res, info, state)
            else:
                with self.backend.input_guard():
                    self._focus_window_for_input(info)
            if text:
                with self.backend.input_guard():
                    self.backend.type_text(text)
            if submit:
                with self.backend.input_guard():
                    self.backend.press_keys("Enter")
            via = "keyboard"
        base = {
            "ref": res.ref if res is not None else None,
            "via": via,
            "text_len": len(text),
            "submitted": bool(submit),
        }
        return self._finish_action(
            before, before_ids, action_name="type", base_result=base
        )

    def press(self, keys: str, ref: str | None = None) -> dict[str, Any]:
        try:
            inputs.parse_chord(keys)
        except ToolError:
            raise
        self._ensure_dialog_free()
        self._sync_foreground()
        res: ResolvedElement | None = None
        if ref is not None:
            res, info, state = self._resolve_ref_for_action(ref)
            target_ref = res.window.ref
        elif self._message_input:
            raise self._not_focusable(
                "当前无交互式桌面/使用窗口消息输入，press 需要提供 ref 才能定位目标控件",
                hint="提供 ref 参数定位控件；或保持交互式桌面后对当前焦点发送按键",
            )
        else:
            info, token = self._target_window()
            target_ref = token.ref
        before = self.actor.capture_snapshot(window_ref=target_ref)
        before_ids = self._visible_window_ids()
        if res is not None and self._message_input:
            if not self.backend.message_press(res.handle, keys):
                raise self._not_focusable(
                    f"元素没有可用于窗口消息按键的句柄：{res.ref}",
                    ref=res.ref,
                    hint="保持交互式桌面，或改用 click/fill 等 Pattern 动作",
                )
            via = "message"
        else:
            if res is not None:
                self._focus_for_keyboard(res, info, state)
            else:
                with self.backend.input_guard():
                    self._focus_window_for_input(info)
            with self.backend.input_guard():
                self.backend.press_keys(keys)
            via = "keyboard"
        base = {
            "ref": res.ref if res is not None else None,
            "via": via,
            "keys": keys,
        }
        return self._finish_action(
            before, before_ids, action_name="press", base_result=base
        )

    def toggle(self, ref: str) -> dict[str, Any]:
        self._ensure_dialog_free()
        self._sync_foreground()
        res, info, state = self._resolve_ref_for_action(ref)
        if "toggle" not in set(state.patterns):
            raise ToolError(
                "unsupported_action",
                f"元素不支持 TogglePattern：{res.ref}",
                hint="可改用 click(ref) 切换",
                details={"ref": res.ref},
            )
        before = self.actor.capture_snapshot(window_ref=res.window.ref)
        before_ids = self._visible_window_ids()
        new_state = self.backend.toggle(res.handle)
        base = {"ref": res.ref, "via": "toggle", "checked": new_state, "state": new_state}
        return self._finish_action(
            before, before_ids, action_name="toggle", base_result=base
        )

    # ---- select ---------------------------------------------------------
    @staticmethod
    def _option_matches(name: str, option: str) -> int:
        hay = (name or "").strip().casefold()
        needle = option.strip().casefold()
        if not hay or not needle:
            return 0
        if hay == needle:
            return 2
        if needle in hay:
            return 1
        return 0

    def _search_option_nodes(self, nodes: list[RawNode], option: str) -> RawNode | None:
        best: tuple[int, RawNode] | None = None
        for node in nodes:
            if node.control_type not in ITEM_ROLES and "selectionitem" not in node.patterns:
                continue
            names = [display_name(node)]
            if node.value and not node.is_password:
                names.append(node.value)
            score = max((self._option_matches(item, option) for item in names), default=0)
            if score > 0 and (best is None or score > best[0]):
                best = (score, node)
                if score == 2:
                    break
        return best[1] if best else None

    def _find_option_item(
        self, res: ResolvedElement, info: WindowInfo, option: str
    ) -> RawNode | None:
        tree = self.actor.tree_for_window(info.window_id)
        if tree.root is not None and tree.error is None:
            combo_id = res.entry.runtime_id
            for child in tree.root.children:
                for node in child.walk():
                    if combo_id and node.runtime_id == combo_id:
                        found = self._search_option_nodes(list(node.walk())[1:], option)
                        if found is not None:
                            return found
                        break
            found = self._search_option_nodes(
                [node for child in tree.root.children for node in child.walk()], option
            )
            if found is not None and found.control_type in ITEM_ROLES:
                return found
        try:
            popups = [
                w
                for w in self.backend.list_windows(
                    include_minimized=False, include_untitled=True
                )
                if w.pid == info.pid
                and w.window_id != info.window_id
                and w.class_name in ("ComboLBox", "#32768", "ListBox")
            ]
        except Exception:
            popups = []
        for popup in popups:
            ptree = self.actor.tree_for_window(popup.window_id)
            if ptree.root is None or ptree.error:
                continue
            found = self._search_option_nodes(
                [node for child in ptree.root.children for node in child.walk()], option
            )
            if found is not None:
                return found
        return None

    def _click_raw_node(self, node: RawNode, info: WindowInfo) -> str:
        if node.handle is None:
            return ""
        if "selectionitem" in node.patterns:
            try:
                if self.backend.select_item(node.handle):
                    return "selection"
            except Exception:
                pass
        if "invoke" in node.patterns:
            job = self.backend.begin_invoke(
                node.handle,
                window_id=info.window_id,
                runtime_id=node.runtime_id,
                path=node.path,
                framework_id=node.framework_id,
                class_name=node.class_name,
                action="invoke",
                descriptor=ElementDescriptor(
                    process_id=info.pid,
                    control_type=node.control_type,
                    automation_id=node.automation_id,
                    class_name=node.class_name,
                    name=node.name,
                    framework_id=node.framework_id,
                ),
                control_type=node.control_type,
                name=node.name,
                automation_id=node.automation_id,
            )
            try:
                deadline = time.monotonic() + max(4.0, self.settings.settle_timeout)
                while job.status == "pending" and time.monotonic() < deadline:
                    self.backend.poll_invoke(job)
                    if job.status == "pending":
                        time.sleep(0.04)
                if job.status == "done":
                    return "invoke"
            finally:
                self.backend.end_invoke(job)
        if self._message_input:
            if self.backend.message_click(node.handle, "left", 1):
                return "message"
            return ""
        rect = node.rect
        if rect is not None and not rect.empty:
            with self.backend.input_guard():
                self._focus_window_for_input(info)
                cx, cy = rect.center
                self.backend.click_point(cx, cy, "left", 1)
            return "mouse"
        return ""

    def select(self, ref: str, option: str) -> dict[str, Any]:
        if not isinstance(option, str) or not option.strip():
            raise ToolError("invalid_argument", "option 不能为空")
        option = option.strip()
        self._ensure_dialog_free()
        self._sync_foreground()
        res, info, state = self._resolve_ref_for_action(ref)
        patterns = set(state.patterns)
        before = self.actor.capture_snapshot(window_ref=res.window.ref)
        before_ids = self._visible_window_ids()
        via: str | None = None
        if (
            "selectionitem" in patterns
            and state.control_type in ITEM_ROLES
            and self._option_matches(state.name or display_name_from_state(state), option) > 0
        ):
            if self.backend.select_item(res.handle):
                via = "selection"
        if via is None and "value" in patterns and state.is_readonly is not True:
            try:
                if self.backend.set_value(res.handle, option):
                    current = self.backend.get_value(res.handle)
                    if current is not None and current.strip().casefold() == option.casefold():
                        via = "value"
            except Exception:
                via = None
        if via is None and "expandcollapse" in patterns:
            try:
                self.backend.expand_collapse(res.handle, expand=True)
            except Exception:
                pass
            time.sleep(0.15)
            try:
                item = self._find_option_item(res, info, option)
                if item is not None:
                    chosen_via = self._click_raw_node(item, info)
                    if chosen_via:
                        via = chosen_via
            finally:
                try:
                    self.backend.expand_collapse(res.handle, expand=False)
                except Exception:
                    pass
        if via is None and "value" in patterns:
            if self._message_input:
                current = self.backend.get_value(res.handle)
                initial = (current or "").strip().casefold()
                if initial == option.casefold():
                    via = "message"
                else:
                    for _ in range(60):
                        if not self.backend.message_press(res.handle, "Down"):
                            raise self._not_focusable(
                                f"元素没有可用于窗口消息按键的句柄：{res.ref}",
                                ref=res.ref,
                                hint="改用 ValuePattern/SelectionItem/ExpandCollapse 等 UIA Pattern，或保持交互式桌面",
                            )
                        time.sleep(0.06)
                        value = self.backend.get_value(res.handle)
                        if value is not None and value.strip().casefold() == option.casefold():
                            via = "message"
                            break
                        if value is not None and value.strip().casefold() == initial:
                            break
            else:
                try:
                    self._focus_for_keyboard(res, info, state)
                    current = self.backend.get_value(res.handle)
                    initial = (current or "").strip().casefold()
                    if initial == option.casefold():
                        via = "keyboard"
                    else:
                        for _ in range(60):
                            with self.backend.input_guard():
                                self.backend.press_keys("Down")
                            time.sleep(0.06)
                            value = self.backend.get_value(res.handle)
                            if value is not None and value.strip().casefold() == option.casefold():
                                via = "keyboard"
                                break
                            if value is not None and value.strip().casefold() == initial:
                                break
                except ToolError as exc:
                    if exc.code in ("elevation_required", "focus_failed"):
                        raise
        if via is None:
            raise ToolError(
                "action_failed",
                f"未能选择选项：{option}",
                hint="先 snapshot 查看下拉框/列表的可选 token，或改用 click(ref) 点击匹配的 listitem",
                details={"ref": res.ref, "option": option},
            )
        base = {"ref": res.ref, "via": via, "option": option}
        return self._finish_action(
            before, before_ids, action_name="select", base_result=base
        )

    # ---- scroll / hover / click_at --------------------------------------
    def scroll(
        self, ref: str | None = None, direction: str = "down", amount: int = 600
    ) -> dict[str, Any]:
        if direction not in ("up", "down", "left", "right"):
            raise ToolError(
                "invalid_argument", f"不支持的滚动方向：{direction}", hint="up / down / left / right"
            )
        if isinstance(amount, bool) or not isinstance(amount, int) or not 1 <= amount <= 24000:
            raise ToolError("invalid_argument", "amount 必须是 1..24000 的整数")
        self._ensure_dialog_free()
        self._sync_foreground()
        res: ResolvedElement | None = None
        if ref is not None:
            res, info, state = self._resolve_ref_for_action(ref, require_enabled=False)
            target_ref = res.window.ref
            handle = res.handle
            rect = state.rect
        else:
            info, token = self._target_window()
            target_ref = token.ref
            handle = None
            rect = info.rect
        before = self.actor.capture_snapshot(window_ref=target_ref)
        before_ids = self._visible_window_ids()
        via: str | None = None
        if handle is not None and "scroll" in set(state.patterns):
            try:
                if self.backend.scroll_pattern(handle, direction, amount):
                    via = "pattern"
            except Exception:
                via = None
        if via is None:
            if res is not None:
                rect = self.backend.bounding_rect(res.handle) or state.rect
            if rect is None or rect.empty:
                raise ToolError(
                    "not_actionable",
                    "无法确定滚动位置（元素或窗口没有可用区域）",
                    hint="先 window_focus 恢复窗口",
                    details={"reason": "offscreen"},
                )
            if self._message_input:
                if not self.backend.message_scroll(
                    res.handle if res is not None else None,
                    info.window_id,
                    direction,
                    amount,
                ):
                    raise self._not_focusable(
                        "当前使用窗口消息输入，但元素/窗口没有可用于滚轮消息的窗口句柄",
                        ref=res.ref if res is not None else None,
                        hint="改用 ScrollPattern 可滚动容器，或保持交互式桌面",
                    )
                via = "message"
            else:
                cx, cy = rect.center
                with self.backend.input_guard():
                    self._focus_window_for_input(info)
                    self.backend.mouse_wheel(cx, cy, direction, amount)
                via = "wheel"
        base = {
            "ref": res.ref if res is not None else None,
            "via": via,
            "direction": direction,
            "amount": amount,
        }
        return self._finish_action(
            before, before_ids, action_name="scroll", base_result=base
        )

    def hover(self, ref: str) -> dict[str, Any]:
        self._ensure_dialog_free()
        self._sync_foreground()
        res, info, state = self._resolve_ref_for_action(ref, require_enabled=False)
        before = self.actor.capture_snapshot(window_ref=res.window.ref)
        before_ids = self._visible_window_ids()
        if self._message_input:
            if not self.backend.message_hover(res.handle):
                raise self._not_focusable(
                    f"元素没有可用于窗口消息悬停的句柄：{res.ref}",
                    ref=res.ref,
                    hint="悬停提示/菜单通常依赖真实鼠标，需要交互式桌面；可改用 snapshot/click/fill",
                )
            via = "message"
        else:
            with self.backend.input_guard():
                self._focus_window_for_input(info)
                rect = self.backend.bounding_rect(res.handle) or state.rect
                if rect is None or rect.empty:
                    raise ToolError(
                        "not_actionable",
                        f"元素没有可悬停区域：{res.ref}",
                        hint="先 window_focus 恢复窗口，或滚动使其可见",
                        details={"ref": res.ref, "reason": "offscreen"},
                    )
                cx, cy = rect.center
                self.backend.move_mouse(cx, cy)
            via = "mouse"
        base = {"ref": res.ref, "via": via}
        return self._finish_action(
            before, before_ids, action_name="hover", base_result=base
        )

    def click_at(
        self, x: float, y: float, button: str = "left", count: int = 1
    ) -> dict[str, Any]:
        if not self.settings.allow_coordinates:
            raise ToolError(
                "policy_blocked",
                "click_at 已禁用（默认只允许 token 选择，不让 LLM 生成坐标）",
                hint="先用 snapshot 获取 token 再调用 click；如确需坐标逃生口，启动服务时加 --allow-coordinates",
            )
        if button not in ("left", "right", "middle"):
            raise ToolError("invalid_argument", f"不支持的鼠标键：{button}", hint="left / right / middle")
        if isinstance(count, bool) or not isinstance(count, int) or count not in (1, 2):
            raise ToolError("invalid_argument", "count 必须是 1 或 2")
        for name, value in (("x", x), ("y", y)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ToolError("invalid_argument", f"{name} 必须是有限数字")
            if abs(float(value)) > 100000:
                raise ToolError("invalid_argument", f"{name} 超出合理范围")
        self._ensure_dialog_free()
        self._sync_foreground()
        info, token = self._target_window()
        before = self.actor.capture_snapshot(window_ref=token.ref)
        before_ids = self._visible_window_ids()
        with self.backend.input_guard():
            if not self._message_input:
                self._focus_window_for_input(info)
            self.backend.click_point(int(round(x)), int(round(y)), button, count)
        base = {
            "ref": None,
            "via": "message" if self._message_input else "mouse",
            "x": float(x),
            "y": float(y),
        }
        return self._finish_action(
            before, before_ids, action_name="click_at", base_result=base
        )

    # ---- wait_for -------------------------------------------------------
    def wait_for(
        self,
        *,
        window_title_contains: str | None = None,
        text: str | None = None,
        ref: str | None = None,
        state: str = "visible",
        value: str | None = None,
        timeout: float = 10.0,
        poll: float = 0.2,
    ) -> dict[str, Any]:
        state = (state or "visible").strip().lower()
        if state not in ("visible", "enabled", "gone", "value"):
            raise ToolError(
                "invalid_argument", f"不支持的 state：{state}", hint="visible / enabled / gone / value"
            )
        try:
            timeout_f = float(timeout)
            poll_f = float(poll)
        except (TypeError, ValueError) as exc:
            raise ToolError("invalid_argument", "timeout/poll 必须是数字") from exc
        if not 0.05 <= timeout_f <= 300:
            raise ToolError("invalid_argument", "timeout 必须在 0.05..300 秒之间")
        if not 0.02 <= poll_f <= 5.0:
            raise ToolError("invalid_argument", "poll 必须在 0.02..5 秒之间")
        if state == "value" and (value is None or ref is None):
            raise ToolError("invalid_argument", "state=value 需要同时提供 ref 与 value")
        if value is not None and ref is None:
            raise ToolError("invalid_argument", "value 条件需要提供 ref")
        if not any([window_title_contains, text, ref]):
            raise ToolError(
                "invalid_argument",
                "至少提供一个等待条件：window_title_contains / text / ref",
            )
        self._sync_foreground()
        if ref is not None:
            if not isinstance(ref, str) or not ref.strip():
                raise ToolError("invalid_argument", "ref 不能为空")
            try:
                self.registry.get_element(ref.strip())
            except ToolError as exc:
                if exc.code == "stale_ref" and state == "gone":
                    return {
                        "matched": True,
                        "timed_out": False,
                        "partial": False,
                        "elapsed_ms": 0.0,
                        "last_state": {"ref": {"ref": ref.strip(), "gone": True}},
                    }
                raise
        start = time.monotonic()
        deadline = start + timeout_f
        last_state: dict[str, Any] = {}
        while True:
            ok, last_state = self._eval_wait(
                window_title_contains=window_title_contains,
                text=text,
                ref=ref,
                state=state,
                value=value,
                poll=poll_f,
            )
            elapsed_ms = round((time.monotonic() - start) * 1000, 1)
            if ok:
                return {
                    "matched": True,
                    "timed_out": False,
                    "partial": False,
                    "elapsed_ms": elapsed_ms,
                    "last_state": last_state,
                }
            now = time.monotonic()
            if now >= deadline:
                return {
                    "matched": False,
                    "timed_out": True,
                    "partial": True,
                    "elapsed_ms": elapsed_ms,
                    "last_state": last_state,
                    "hint": "等待超时；可查看 last_state，或增大 timeout 后重试",
                }
            time.sleep(min(poll_f, max(0.01, deadline - now)))

    def _eval_wait(
        self,
        *,
        window_title_contains: str | None,
        text: str | None,
        ref: str | None,
        state: str,
        value: str | None,
        poll: float,
    ) -> tuple[bool, dict[str, Any]]:
        result: dict[str, Any] = {}
        ok_all = True
        windows = self.backend.list_windows(include_minimized=False)
        candidate_infos: list[WindowInfo] = []
        if window_title_contains:
            needle = window_title_contains.casefold()
            matched = [w for w in windows if needle in (w.title or "").casefold()]
            result["window_title_contains"] = bool(matched)
            result["matching_titles"] = [w.title for w in matched[:5]]
            candidate_infos = matched
            ok_all = ok_all and bool(matched)
        ref_window_id: int | None = None
        if ref:
            try:
                entry = self.registry.get_element(ref.strip())
                win_tok = self.registry.get_window(entry.window_ref)
                ref_window_id = win_tok.window_id
            except ToolError:
                ref_window_id = None
        if text:
            needle = text.casefold()
            if window_title_contains:
                search_windows = candidate_infos
            elif ref_window_id:
                info = self.backend.get_window(ref_window_id)
                search_windows = [info] if info is not None else []
            else:
                fg = self.backend.foreground_window()
                search_windows = [fg] if fg is not None else []
            found = False
            for win in search_windows:
                tree = self.backend.get_tree(
                    win.window_id, max_depth=24, raw_node_limit=RAW_NODE_LIMIT
                )
                if tree.error or tree.root is None:
                    continue
                for child in tree.root.children:
                    for node in child.walk():
                        fields = [node.name, node.help_text, node.automation_id]
                        if node.value and not node.is_password:
                            fields.append(node.value)
                        if any(needle in (item or "").casefold() for item in fields):
                            found = True
                            break
                    if found:
                        break
                if found:
                    break
            result["text"] = found
            ok_all = ok_all and found
        if ref:
            cleaned = ref.strip()
            try:
                res = resolve_element(self.registry, self.backend, cleaned)
                st = self.backend.describe(res.handle)
            except ToolError as exc:
                if exc.code == "stale_ref":
                    gone = True
                    ref_state = {"ref": cleaned, "exists": False, "gone": True}
                    visible_ok = False
                    enabled_ok = False
                    value_ok = False
                    if state == "gone":
                        current_ok = True
                    elif state == "visible":
                        current_ok = False
                    elif state == "enabled":
                        current_ok = False
                    else:
                        current_ok = False
                    ref_state["gone"] = True
                    result["ref"] = ref_state
                    ok_all = ok_all and current_ok
                else:
                    raise
            else:
                if st is None:
                    visible_ok = enabled_ok = False
                    ref_state = {"ref": cleaned, "exists": False, "gone": True}
                    current_ok = state == "gone"
                else:
                    visible_ok = (not st.is_offscreen) and not (st.rect is not None and st.rect.empty)
                    enabled_ok = visible_ok and st.is_enabled
                    current_value = None
                    if state == "value":
                        try:
                            current_value = self.backend.get_value(res.handle)
                        except Exception:
                            current_value = None
                    ref_state = {
                        "ref": cleaned,
                        "exists": True,
                        "visible": visible_ok,
                        "enabled": st.is_enabled,
                        "value": "•••"
                        if st.is_password
                        else (_truncate(current_value, 120) if current_value is not None else None),
                    }
                    if state == "visible":
                        current_ok = visible_ok
                    elif state == "enabled":
                        current_ok = enabled_ok
                    elif state == "gone":
                        current_ok = not visible_ok
                        ref_state["gone"] = not visible_ok
                    else:
                        current_ok = (
                            current_value is not None
                            and _normalize_newlines(current_value)
                            == _normalize_newlines(str(value))
                        )
                result["ref"] = ref_state
                ok_all = ok_all and current_ok
        return ok_all, result

    # ---- form_state -----------------------------------------------------
    def form_state(self, window: str | None = None) -> dict[str, Any]:
        self._sync_foreground()
        if window is not None:
            token, info = resolve_window(self.registry, self.backend, window)
        else:
            info = self.backend.foreground_window()
            if info is None:
                stats = empty_stats(self.registry)
                return {
                    "window": None,
                    "fields": [],
                    "count": 0,
                    "diagnostics": diagnostics("no_window", stats),
                }
            token = self.registry.register_window(info)
        self.registry.update_window(token, info)
        if info.elevated:
            stats = empty_stats(self.registry)
            return {
                "window": info.public(token.ref),
                "fields": [],
                "count": 0,
                "diagnostics": diagnostics("elevation_required", stats),
            }
        if info.minimized:
            stats = empty_stats(self.registry)
            return {
                "window": info.public(token.ref),
                "fields": [],
                "count": 0,
                "diagnostics": diagnostics("window_minimized", stats),
            }
        tree = self.backend.get_tree(
            info.window_id, max_depth=24, raw_node_limit=RAW_NODE_LIMIT
        )
        if tree.error:
            reason = tree.error if tree.error in ("no_uia_nodes", "uia_unavailable", "elevation_required") else "no_uia_nodes"
            stats = empty_stats(self.registry)
            return {
                "window": info.public(token.ref),
                "fields": [],
                "count": 0,
                "diagnostics": diagnostics(reason, stats, tree.error_detail),
            }
        fields: list[dict[str, Any]] = []
        if tree.root is not None:
            for child in tree.root.children:
                for node in child.walk():
                    if node.control_type not in FORM_ROLES or node.is_offscreen:
                        continue
                    if node.control_type == "document" and "value" not in node.patterns:
                        continue
                    entry = self.registry.register_element(token, node)
                    is_password = bool(node.is_password)
                    if is_password:
                        field_value: str | None = "•••"
                    elif node.value not in (None, ""):
                        field_value = _truncate(str(node.value), 160)
                    elif node.control_type in ("edit", "document", "combobox"):
                        field_value = ""
                    else:
                        field_value = None
                    if is_password:
                        field_type = "password"
                    elif node.control_type in ("edit", "document"):
                        field_type = "text"
                    elif node.control_type == "combobox":
                        field_type = "select"
                    elif node.control_type == "checkbox":
                        field_type = "checkbox"
                    elif node.control_type == "radiobutton":
                        field_type = "radio"
                    elif node.control_type == "slider":
                        field_type = "range"
                    else:
                        field_type = "number"
                    checked = node.toggle_state if "toggle" in node.patterns else None
                    help_text = (node.help_text or node.full_description or "").strip() or None
                    error = (node.item_status or "").strip() or None
                    if error is None and node.is_invalid:
                        error = help_text or "控件报告输入无效"
                    fields.append(
                        {
                            "ref": entry.ref,
                            "role": node.control_type,
                            "type": field_type,
                            "name": display_name(node)[:120],
                            "value": field_value,
                            "checked": checked,
                            "enabled": bool(node.is_enabled),
                            "required": bool(node.is_required),
                            "valid": not node.is_invalid,
                            "help": help_text,
                            "error": error,
                            "patterns": sorted(node.patterns),
                        }
                    )
                    if len(fields) >= 100:
                        break
                if len(fields) >= 100:
                    break
        payload: dict[str, Any] = {
            "window": info.public(token.ref),
            "fields": fields,
            "count": len(fields),
            "stats": {
                "raw_nodes": tree.total_nodes,
                "visible_nodes": tree.visible_nodes,
            },
        }
        if not fields and tree.total_nodes == 0:
            payload["diagnostics"] = diagnostics("no_uia_nodes", empty_stats(self.registry))
        return payload

    # ---- app_launch -----------------------------------------------------
    def app_launch(
        self,
        target: str,
        args: list[str] | None = None,
        wait_timeout: float = 10.0,
    ) -> dict[str, Any]:
        if not isinstance(target, str) or not target.strip():
            raise ToolError("invalid_argument", "target 不能为空")
        target = target.strip()
        if len(target) > 512:
            raise ToolError("invalid_argument", "target 过长")
        if args is not None:
            if not isinstance(args, list) or len(args) > 32:
                raise ToolError("invalid_argument", "args 必须是最多 32 项的字符串数组")
            cleaned_args: list[str] = []
            for item in args:
                if not isinstance(item, str) or len(item) > 512 or "\x00" in item:
                    raise ToolError("invalid_argument", "args 中存在非法参数")
                cleaned_args.append(item)
        else:
            cleaned_args = []
        try:
            wait_value = float(wait_timeout)
        except (TypeError, ValueError) as exc:
            raise ToolError("invalid_argument", "wait_timeout 必须是数字") from exc
        if not 0.1 <= wait_value <= 120:
            raise ToolError("invalid_argument", "wait_timeout 必须在 0.1..120 秒之间")
        self._ensure_dialog_free()
        self._sync_foreground()
        before_ids = self._visible_window_ids()
        start = time.monotonic()
        protocol = PROTOCOL_RE.match(target)
        scheme = protocol.group(1).lower() if protocol else ""
        is_protocol = False
        if protocol and ("://" in target or scheme == "mailto"):
            if scheme not in ALLOWED_PROTOCOLS:
                raise ToolError(
                    "policy_blocked",
                    f"不允许的协议：{scheme}",
                    hint="app_launch 仅支持 http/https/mailto 协议 URL 或可执行程序",
                )
            is_protocol = True
        launched_pid: int | None = None
        expected_names: set[str] = set()
        if is_protocol:
            try:
                os.startfile(target)  # type: ignore[attr-defined]
            except OSError as exc:
                raise ToolError(
                    "app_launch_failed",
                    f"无法打开协议 URL：{exc}",
                    hint="检查默认浏览器/邮件客户端是否已配置",
                ) from exc
        else:
            exe_path = self._resolve_executable(target)
            app_name = os.path.basename(exe_path)
            ensure_app_allowed(
                app_name, exe_path, self.actor.allow_apps, self.actor.deny_apps
            )
            try:
                proc = subprocess.Popen(
                    [exe_path, *cleaned_args],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
            except OSError as exc:
                raise ToolError(
                    "app_launch_failed",
                    f"启动失败：{exc}",
                    hint="检查可执行文件路径与权限",
                    details={"target": target},
                ) from exc
            launched_pid = int(proc.pid)
            lowered = app_name.casefold()
            expected_names = {lowered, lowered[:-4] if lowered.endswith(".exe") else lowered}
        found_window: WindowInfo | None = None
        deadline = start + wait_value
        while True:
            windows = self.backend.list_windows(include_minimized=False)
            new_windows = [w for w in windows if w.window_id not in before_ids]
            if new_windows:
                found_window = self._pick_launched_window(
                    new_windows, launched_pid, expected_names
                )
                if found_window is not None:
                    break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.15)
        elapsed_ms = round((time.monotonic() - start) * 1000, 1)
        if found_window is None:
            return {
                "action": "app_launch",
                "target": target,
                "launched_pid": launched_pid,
                "window": None,
                "partial": True,
                "timed_out": True,
                "elapsed_ms": elapsed_ms,
                "hint": "未在超时内检测到新窗口；可稍后调用 window_list 查看",
            }
        self._sync_foreground()
        token = self.registry.register_window(found_window)
        self.registry.update_window(token, found_window)
        return {
            "action": "app_launch",
            "target": target,
            "launched_pid": launched_pid,
            "window": found_window.public(token.ref),
            "partial": False,
            "timed_out": False,
            "elapsed_ms": elapsed_ms,
        }

    @staticmethod
    def _resolve_executable(target: str) -> str:
        cleaned = target.strip().strip('"')
        if os.path.exists(cleaned):
            if os.path.isdir(cleaned):
                raise ToolError("invalid_argument", f"target 是目录而不是可执行文件：{target}")
            return os.path.abspath(cleaned)
        if os.path.sep in cleaned or "/" in cleaned or "\\" in cleaned:
            raise ToolError(
                "app_not_found",
                f"找不到可执行文件：{target}",
                hint="检查路径是否正确",
            )
        alias = KNOWN_APPS.get(cleaned.casefold())
        candidate = alias or cleaned
        found = shutil.which(candidate)
        if found:
            return found
        raise ToolError(
            "app_not_found",
            f"找不到可执行文件：{target}",
            hint="提供完整路径，或使用 PATH 中可用的程序（如 notepad.exe、calc.exe）",
        )

    def _pick_launched_window(
        self,
        new_windows: list[WindowInfo],
        launched_pid: int | None,
        expected_names: set[str],
    ) -> WindowInfo | None:
        related: set[int] = set()
        if launched_pid:
            related.add(launched_pid)
            try:
                import psutil

                proc = psutil.Process(launched_pid)
                for child in proc.children(recursive=True):
                    related.add(int(child.pid))
            except Exception:
                pass
        for window in new_windows:
            if window.pid in related:
                return window
        for window in new_windows:
            name = (window.process or "").casefold()
            if name in expected_names or any(
                expected and (expected in name or name in expected)
                for expected in expected_names
            ):
                return window
        for window in new_windows:
            if window.foreground:
                return window
        return new_windows[0] if new_windows else None

    # ---- dialog ---------------------------------------------------------
    def dialog(
        self,
        action: str = "accept",
        button_ref: str | None = None,
        text: str | None = None,
    ) -> dict[str, Any]:
        action = (action or "").strip().lower()
        if action not in ("accept", "dismiss"):
            raise ToolError("invalid_argument", f"未知 dialog action：{action}", hint="accept / dismiss")
        if text is not None and not isinstance(text, str):
            raise ToolError("invalid_argument", "text 必须是字符串")
        self._sync_foreground()
        dialog: dict[str, Any] | None = None
        stale_pending = False
        windows = self.backend.list_windows(include_minimized=False)
        ids = {w.window_id for w in windows}
        pending_hwnd = self.actor.pending_dialog_hwnd
        if self.actor.pending_dialog is not None and pending_hwnd:
            if pending_hwnd in ids:
                info = self.backend.get_window(pending_hwnd)
                if info is not None:
                    dialog = {
                        "info": self.actor.pending_dialog,
                        "window": info,
                        "window_ref": self.actor.pending_dialog_window or "",
                        "window_id": info.window_id,
                    }
            if dialog is None:
                stale_pending = True
                self._clear_pending_dialog()
        if dialog is None:
            dialogs = [w for w in windows if w.is_dialog]
            if dialogs:
                dialog = self._build_dialog_info(dialogs[0])
            elif stale_pending:
                raise ToolError(
                    "dialog_lost",
                    "之前记录的模态对话框已不存在（可能已被关闭）",
                    hint="重新 snapshot 查看当前窗口状态",
                )
            else:
                raise ToolError(
                    "dialog_not_open",
                    "当前没有打开的模态对话框",
                    hint="只有当动作返回 dialog_open 或屏幕上存在模态对话框时才可调用 dialog",
                )
        before = self.actor.capture_snapshot(window_ref=dialog["window_ref"])
        before_ids = self._visible_window_ids()
        dialog_action = self._handle_dialog(dialog, action, button_ref, text)
        base = {
            "ref": dialog_action.get("button_ref"),
            "via": dialog_action.get("via"),
            "dialog": dialog["info"],
            "dialog_action": dialog_action,
        }
        return self._finish_action(
            before, before_ids, action_name="dialog", base_result=base
        )


def display_name_from_state(state: ElementState) -> str:
    for candidate in (state.name, state.help_text, state.automation_id):
        if candidate and candidate.strip():
            return candidate.strip()
    if state.value and not state.is_password:
        return state.value.strip()[:80]
    return state.control_type
