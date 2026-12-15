from __future__ import annotations

import os
from typing import Iterable

from .errors import ToolError

MAX_APP_ENTRIES = 64
MAX_APP_ENTRY_LEN = 260


def normalize_app_list(values: Iterable[str] | str | None) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        items = [item.strip() for item in values.split(",")]
    else:
        items = [str(item).strip() for item in values]
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not item:
            continue
        if len(item) > MAX_APP_ENTRY_LEN:
            raise ToolError("invalid_argument", f"应用名过长：{item[:40]}…")
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(item)
    if len(cleaned) > MAX_APP_ENTRIES:
        raise ToolError("invalid_argument", f"应用列表最多 {MAX_APP_ENTRIES} 项")
    return tuple(cleaned)


def _norm_path(value: str) -> str:
    return os.path.normcase(os.path.normpath(value.strip().strip('"')))


def _entry_matches(entry: str, process_name: str, exe_path: str) -> bool:
    lowered = entry.casefold()
    proc = (process_name or "").casefold()
    proc_no_ext = proc[:-4] if proc.endswith(".exe") else proc
    if "/" in entry or "\\" in entry:
        if not exe_path:
            return False
        return _norm_path(entry) == _norm_path(exe_path)
    if lowered.endswith(".exe"):
        return lowered == proc
    return lowered in (proc, proc_no_ext)


def match_app(
    process_name: str,
    exe_path: str,
    allow_apps: Iterable[str],
    deny_apps: Iterable[str],
) -> tuple[bool, str | None]:
    deny = list(deny_apps or ())
    allow = list(allow_apps or ())
    for entry in deny:
        if _entry_matches(entry, process_name, exe_path):
            return False, f"应用 {process_name or '?'} 在 deny_apps 中"
    if allow:
        for entry in allow:
            if _entry_matches(entry, process_name, exe_path):
                return True, None
        return False, f"应用 {process_name or '?'} 不在 allow_apps 中"
    return True, None


def ensure_app_allowed(
    process_name: str,
    exe_path: str,
    allow_apps: Iterable[str],
    deny_apps: Iterable[str],
) -> None:
    allowed, reason = match_app(process_name, exe_path, allow_apps, deny_apps)
    if not allowed:
        raise ToolError(
            "policy_blocked",
            reason or "应用被策略禁止",
            hint="调整会话的 allow_apps/deny_apps，或改用允许的应用",
            details={"process": process_name, "exe": exe_path or None},
        )
