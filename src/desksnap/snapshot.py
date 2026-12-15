from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from .backends.base import RawNode, TreeSnapshot
from .tokens import TokenRegistry, WindowToken

INTERACTIVE_PATTERNS = {
    "invoke",
    "toggle",
    "selectionitem",
    "expandcollapse",
    "rangevalue",
    "scroll",
}
INTERACTIVE_ROLES = {
    "button",
    "checkbox",
    "combobox",
    "edit",
    "hyperlink",
    "listitem",
    "menuitem",
    "radiobutton",
    "slider",
    "spinner",
    "tabitem",
    "treeitem",
    "splitbutton",
}
CONTENT_ROLES = {
    "text",
    "document",
    "edit",
    "listitem",
    "dataitem",
    "tabitem",
    "menuitem",
    "treeitem",
    "hyperlink",
    "image",
}
STRUCTURAL_ROLES = {
    "window",
    "dialog",
    "tab",
    "list",
    "table",
    "menu",
    "menubar",
    "toolbar",
    "tree",
    "datagrid",
    "statusbar",
    "titlebar",
    "header",
}
CONTAINER_ROLES = {"pane", "group", "custom"}

ATTR_ORDER = (
    "value",
    "type",
    "checked",
    "selected",
    "expanded",
    "disabled",
    "readonly",
    "required",
    "invalid",
    "focused",
    "live",
)
MAX_NAME_CHARS = 120
MAX_VALUE_CHARS = 160
MAX_DIFF_ITEMS = 20

REASON_HINTS = {
    "no_window": "先启动或聚焦一个应用窗口；可用 window_list 查看当前可用窗口",
    "window_minimized": "调用 window_focus(window=...) 恢复窗口后再 snapshot",
    "no_uia_nodes": "窗口存在但 UIA 树为空：确认应用已完全加载，或先 window_focus；M3 将提供视觉兜底",
    "all_offscreen": "窗口内节点全部不可见：确认窗口未最小化/遮挡，或先 window_focus",
    "no_meaningful_nodes": "窗口有可见节点但没有可交互/有内容的节点：该应用可能使用自绘界面，M3 将提供视觉兜底",
    "render_budget": "快照预算过小，未能渲染任何节点：增大 max_nodes / max_chars",
    "uia_unavailable": "UI Automation 初始化失败：确认运行在 Windows 10/11 且 UIAutomationCore 可用，并运行 health 自检",
    "elevation_required": "目标进程权限高于当前进程，无法读取其 UIA 树：以管理员身份运行 desksnap，或改操作非提权窗口",
    "vision_unavailable": "视觉兜底未启用或 OCR 不可用：检查 --vision 配置与本地 OCR 依赖",
}


def is_interactive(node: RawNode) -> bool:
    patterns = set(node.patterns or ())
    if patterns & INTERACTIVE_PATTERNS:
        return True
    if "value" in patterns and not node.is_readonly:
        return True
    return node.control_type in INTERACTIVE_ROLES


def display_name(node: RawNode) -> str:
    for candidate in (node.name, node.help_text, node.automation_id):
        if candidate and candidate.strip():
            return candidate
    if node.value and not node.is_password:
        return node.value
    return ""


def has_content(node: RawNode) -> bool:
    role = node.control_type
    if role == "image":
        return bool(node.name and node.name.strip())
    if role not in CONTENT_ROLES:
        return False
    return bool(
        display_name(node).strip() or node.value not in (None, "") or node.is_password
    )


def _escape(text: str) -> str:
    return (
        str(text)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def _truncate(text: str, limit: int) -> str:
    cleaned = str(text)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)] + "…"


def _quoted(text: str, limit: int) -> str:
    return '"' + _escape(_truncate(text, limit)) + '"'


@dataclass
class RNode:
    raw: RawNode
    children: list["RNode"]
    interactive: bool
    content: bool


def build_render_tree(
    nodes: list[RawNode], *, prefer_interactive: bool = False
) -> list[RNode]:
    ordered = nodes
    if prefer_interactive:
        ordered = sorted(nodes, key=lambda item: 0 if is_interactive(item) else 1)
    out: list[RNode] = []
    for node in ordered:
        sub = build_render_tree(
            node.children, prefer_interactive=prefer_interactive
        )
        interactive = is_interactive(node)
        content = has_content(node)
        keep = interactive or content
        if not keep:
            name = display_name(node).strip()
            if node.control_type in STRUCTURAL_ROLES:
                keep = bool(name) or bool(sub)
            else:
                # 仅当容器（pane/group/custom 等）无名称、无交互、无内容时才折叠，子节点提升
                keep = bool(name)
        if keep:
            out.append(
                RNode(
                    raw=node,
                    children=sub,
                    interactive=interactive,
                    content=content,
                )
            )
        else:
            out.extend(sub)
    return out


def _attrs(node: RawNode) -> list[str]:
    patterns = set(node.patterns or ())
    attrs: list[str] = []
    if node.is_password:
        attrs.append('value="•••"')
        attrs.append('type="password"')
    elif node.value not in (None, ""):
        attrs.append(f"value={_quoted(str(node.value), MAX_VALUE_CHARS)}")
    if node.toggle_state == "on":
        attrs.append("checked")
    elif node.toggle_state == "indeterminate":
        attrs.append("checked=mixed")
    if node.is_selected is True:
        attrs.append("selected")
    if node.expand_state == "expanded":
        attrs.append("expanded")
    elif node.expand_state == "partially":
        attrs.append("expanded=partial")
    if not node.is_enabled:
        attrs.append("disabled")
    if node.is_readonly is True and "value" in patterns:
        attrs.append("readonly")
    if node.is_required is True:
        attrs.append("required")
    if node.is_invalid:
        attrs.append("invalid")
    if node.has_focus:
        attrs.append("focused")
    if node.live:
        attrs.append("live")
    return attrs


def node_line(node: RawNode, ref: str) -> str:
    name = display_name(node)
    parts = [f"- {node.control_type}"]
    if name:
        parts.append(_quoted(name, MAX_NAME_CHARS))
    parts.append(f"[{ref}]")
    parts.extend(_attrs(node))
    return " ".join(parts)


def window_line(window: Any, window_ref: str) -> str:
    title = _quoted(window.title or "", MAX_NAME_CHARS)
    parts = [
        f"- window {title}",
        f"[{window_ref}]",
        f'app="{_escape(_truncate(window.process or "?", 80))}"',
        f"pid={window.pid}",
    ]
    if getattr(window, "foreground", False):
        parts.append("focused")
    if getattr(window, "minimized", False):
        parts.append("minimized")
    return " ".join(parts)


@dataclass
class RenderedSnapshot:
    text: str
    window_line: str
    lines: dict[str, str] = field(default_factory=dict)
    stats: dict[str, Any] = field(default_factory=dict)
    interactive_count: int = 0
    retained_count: int = 0
    empty_reason: str | None = None


def render_snapshot(
    tree: TreeSnapshot,
    window: Any,
    window_ref: str,
    registry: TokenRegistry,
    *,
    max_nodes: int,
    max_chars: int,
    prefer: str | None = None,
) -> RenderedSnapshot:
    wline = window_line(window, window_ref)
    stats: dict[str, Any] = {
        "raw_nodes": int(tree.total_nodes),
        "visible_nodes": int(tree.visible_nodes),
        "retained_nodes": 0,
        "rendered_nodes": 0,
        "rendered_elements": 0,
        "chars": 0,
        "truncated": False,
        "truncation_reason": None,
        "interactive_count": 0,
        "raw_truncated": bool(tree.raw_truncated),
        "depth_truncated": bool(tree.depth_truncated),
        "generation": registry.generation,
        "mode": "uia",
    }
    rendered = RenderedSnapshot(text="", window_line=wline, stats=stats)
    if tree.root is None:
        return rendered
    if tree.error:
        return rendered
    if tree.total_nodes == 0:
        return rendered
    if tree.visible_nodes == 0:
        return rendered

    prefer_interactive = prefer == "interactive"
    rnodes = build_render_tree(
        tree.root.children, prefer_interactive=prefer_interactive
    )
    retained = sum(_count_rnodes(rnodes))
    rendered.retained_count = retained
    stats["retained_nodes"] = retained
    if retained == 0:
        return rendered

    if max_nodes < 1 or len(wline) > max_chars:
        stats["truncated"] = True
        stats["truncation_reason"] = "budget"
        rendered.empty_reason = "render_budget"
        return rendered

    out_lines: list[str] = [wline]
    line_map: dict[str, str] = {}
    nodes_used = 1
    chars_used = len(wline)
    truncated = False
    interactive_count = 0
    element_count = 0

    # Flat preorder list of (RNode, level)
    flat: list[tuple[RNode, int]] = []
    stack: list[tuple[RNode, int]] = [
        (node, 1) for node in reversed(rnodes)
    ]
    while stack:
        rnode, level = stack.pop()
        flat.append((rnode, level))
        for child in reversed(rnode.children):
            stack.append((child, level + 1))

    for rnode, level in flat:
        raw = rnode.raw
        name = display_name(raw)
        estimate = 2 * level + len(raw.control_type) + len(name) + 24
        if nodes_used + 1 > max_nodes or chars_used + 1 + estimate > max_chars:
            truncated = True
            break
        token_entry = registry.register_element(_as_window(window, window_ref), raw)
        line = node_line(raw, token_entry.ref)
        full = "  " * level + line + (":" if rnode.children else "")
        if chars_used + 1 + len(full) > max_chars:
            truncated = True
            break
        out_lines.append(full)
        line_map[token_entry.ref] = line + (":" if rnode.children else "")
        nodes_used += 1
        chars_used += 1 + len(full)
        element_count += 1
        if rnode.interactive:
            interactive_count += 1

    stats["rendered_nodes"] = nodes_used if element_count else 0
    stats["rendered_elements"] = element_count
    stats["interactive_count"] = interactive_count
    stats["truncated"] = truncated
    stats["truncation_reason"] = "budget" if truncated else None

    if element_count == 0:
        rendered.empty_reason = "render_budget"
        if truncated:
            stats["rendered_nodes"] = 0
            stats["chars"] = 0
        return rendered

    text = "\n".join(out_lines)
    rendered.text = text
    rendered.lines = line_map
    rendered.interactive_count = interactive_count
    stats["chars"] = len(text)
    return rendered


def _count_rnodes(nodes: list[RNode]) -> int:
    for node in nodes:
        yield 1
        yield from _count_rnodes(node.children)


def _as_window(window: Any, window_ref: str) -> WindowToken:
    return WindowToken(
        ref=window_ref,
        window_id=getattr(window, "window_id", 0),
        pid=getattr(window, "pid", 0),
        process=getattr(window, "process", ""),
        title=getattr(window, "title", ""),
        class_name=getattr(window, "class_name", ""),
    )


@dataclass
class SnapshotDigest:
    window_ref: str | None
    window_line: str
    lines: dict[str, str]
    text: str
    generation: int
    stats: dict[str, Any] = field(default_factory=dict)


def make_digest(
    rendered: RenderedSnapshot, window_ref: str, generation: int
) -> SnapshotDigest:
    return SnapshotDigest(
        window_ref=window_ref,
        window_line=rendered.window_line,
        lines=dict(rendered.lines),
        text=rendered.text,
        generation=generation,
        stats=dict(rendered.stats),
    )


def diff_snapshots(
    before: SnapshotDigest | None, after: SnapshotDigest
) -> dict[str, Any]:
    old_lines = dict(before.lines) if before is not None else {}
    new_lines = dict(after.lines)
    old_keys = set(old_lines)
    new_keys = set(new_lines)
    added_refs = sorted(new_keys - old_keys, key=_ref_sort_key)
    removed_refs = sorted(old_keys - new_keys, key=_ref_sort_key)
    updated_refs = sorted(
        (ref for ref in old_keys & new_keys if old_lines[ref] != new_lines[ref]),
        key=_ref_sort_key,
    )
    added = [{"ref": ref, "line": new_lines[ref]} for ref in added_refs]
    removed = [{"ref": ref, "line": old_lines[ref]} for ref in removed_refs]
    updated = [
        {"ref": ref, "before": old_lines[ref], "after": new_lines[ref]}
        for ref in updated_refs
    ]
    total_changes = len(added) + len(removed) + len(updated)
    denominator = max(1, len(old_lines) + len(new_lines))
    ratio = min(1.0, round(total_changes / denominator, 3))
    window_changed = (
        before is None
        or before.window_ref != after.window_ref
        or before.window_line != after.window_line
    )
    return {
        "added": added[:MAX_DIFF_ITEMS],
        "removed": removed[:MAX_DIFF_ITEMS],
        "updated": updated[:MAX_DIFF_ITEMS],
        "counts": {
            "added": len(added),
            "removed": len(removed),
            "updated": len(updated),
        },
        "truncated": total_changes > MAX_DIFF_ITEMS * 3,
        "change_ratio": ratio,
        "window_changed": window_changed,
        "changed": bool(total_changes or window_changed),
    }


def _ref_sort_key(ref: str) -> tuple[int, str]:
    digits = "".join(ch for ch in ref if ch.isdigit())
    return (int(digits) if digits else 0, ref)


def tree_digest(tree: TreeSnapshot, *, foreground_hwnd: int | None = None) -> str:
    parts: list[Any] = []
    if tree.error:
        parts.append(("error", tree.error))
    parts.append(("counts", tree.total_nodes, tree.visible_nodes, tree.offscreen_nodes))
    parts.append(("fg", foreground_hwnd))
    if tree.root is not None:
        for node in tree.root.walk():
            parts.append(
                (
                    tuple(node.path),
                    node.control_type,
                    node.name,
                    "•••" if node.is_password else node.value,
                    node.is_enabled,
                    node.is_offscreen,
                    node.has_focus,
                    node.toggle_state if "toggle" in node.patterns else None,
                    node.is_selected,
                    node.expand_state,
                    node.is_readonly,
                    tuple(sorted(node.patterns)),
                    (node.rect.x, node.rect.y, node.rect.width, node.rect.height)
                    if node.rect
                    else None,
                )
            )
    blob = json.dumps(parts, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def diagnostics(reason: str, stats: dict[str, Any], detail: str = "") -> dict[str, Any]:
    payload: dict[str, Any] = {
        "empty": True,
        "reason": reason,
        "hint": REASON_HINTS.get(reason, "查看 service health 与应用状态"),
        "stats": stats,
    }
    if detail:
        payload["detail"] = detail
    return payload


def _match_value(field_value: str, needle: str, exact: bool) -> bool:
    hay = (field_value or "").casefold()
    if not hay:
        return False
    if exact:
        return hay == needle
    return needle in hay


def match_query_node(
    node: RawNode,
    *,
    text: str | None,
    control_type: str | None,
    automation_id: str | None,
    class_name: str | None,
    exact: bool,
) -> bool:
    if text:
        needle = text.casefold()
        fields = [node.name, node.help_text, node.automation_id]
        if node.value and not node.is_password:
            fields.append(node.value)
        if node.is_password:
            fields.append(node.name)
        if not any(_match_value(item, needle, exact) for item in fields):
            return False
    if control_type:
        if (node.control_type or "").casefold() != control_type.casefold():
            return False
    if automation_id:
        if not _match_value(node.automation_id, automation_id.casefold(), exact):
            return False
    if class_name:
        if not _match_value(node.class_name, class_name.casefold(), exact):
            return False
    return True


def query_tree(
    tree: TreeSnapshot,
    *,
    text: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    class_name: str | None = None,
    prefer: str = "interactive",
    visible_only: bool = True,
    exact: bool = False,
    limit: int = 20,
) -> tuple[list[RawNode], int]:
    if tree.root is None or tree.error:
        return [], 0
    text = (text or "").strip() or None
    control_type = (control_type or "").strip() or None
    automation_id = (automation_id or "").strip() or None
    class_name = (class_name or "").strip() or None
    matches: list[RawNode] = []
    for child in tree.root.children:
        for node in child.walk():
            if visible_only:
                if node.is_offscreen:
                    continue
                if node.rect is not None and node.rect.empty:
                    continue
            if match_query_node(
                node,
                text=text,
                control_type=control_type,
                automation_id=automation_id,
                class_name=class_name,
                exact=exact,
            ):
                matches.append(node)
    total = len(matches)
    if prefer == "interactive":
        matches.sort(key=lambda item: 0 if is_interactive(item) else 1)
    return matches[:limit], total


def public_candidate(node: RawNode, ref: str) -> dict[str, Any]:
    value: str | None
    if node.is_password:
        value = "•••"
    elif node.value not in (None, ""):
        value = _truncate(str(node.value), MAX_VALUE_CHARS)
    else:
        value = None
    item: dict[str, Any] = {
        "ref": ref,
        "role": node.control_type,
        "name": _truncate(display_name(node), MAX_NAME_CHARS),
        "patterns": sorted(node.patterns),
        "enabled": bool(node.is_enabled),
        "focused": bool(node.has_focus),
        "interactive": is_interactive(node),
    }
    if node.automation_id:
        item["automation_id"] = node.automation_id
    if node.class_name:
        item["class_name"] = node.class_name
    if value is not None:
        item["value"] = value
    if node.is_password:
        item["password"] = True
    if node.toggle_state:
        item["checked"] = node.toggle_state
    if node.is_selected is not None:
        item["selected"] = bool(node.is_selected)
    if node.expand_state:
        item["expanded"] = node.expand_state
    return item
