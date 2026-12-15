from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PORT = 8766
VALID_TRANSPORTS = ("http", "stdio")
VALID_VISION = ("off", "auto", "on")
VALID_INPUT_MODES = ("auto", "message", "sendinput")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw else default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw else default


def _env_list(name: str) -> tuple[str, ...]:
    raw = os.environ.get(name, "")
    return tuple(item.strip() for item in raw.split(",") if item.strip())


@dataclass(frozen=True)
class Settings:
    transport: str = "http"
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    path: str = "/mcp"
    readonly: bool = False
    allow_coordinates: bool = False
    input_mode: str = "auto"
    vision: str = "auto"
    snapshot_max_nodes: int = 400
    snapshot_max_chars: int = 12000
    settle_timeout: float = 5.0
    settle_quiet: float = 0.30
    command_timeout: float = 60.0
    audit_enabled: bool = True
    audit_dir: str = str(PROJECT_ROOT / "var")
    artifact_dir: str = str(PROJECT_ROOT / "var" / "artifacts")
    allow_apps: tuple[str, ...] = ()
    deny_apps: tuple[str, ...] = ()
    default_agent: str = "local"


def _validate(settings: Settings) -> Settings:
    if settings.transport not in VALID_TRANSPORTS:
        raise ValueError(f"transport 必须是 {VALID_TRANSPORTS} 之一")
    if settings.vision not in VALID_VISION:
        raise ValueError(f"vision 必须是 {VALID_VISION} 之一")
    if settings.input_mode not in VALID_INPUT_MODES:
        raise ValueError(f"input_mode 必须是 {VALID_INPUT_MODES} 之一")
    if not 1 <= settings.port <= 65535:
        raise ValueError("port 必须在 1..65535 之间")
    if not str(settings.path).startswith("/"):
        raise ValueError("path 必须以 / 开头")
    if not 1 <= settings.snapshot_max_nodes <= 5000:
        raise ValueError("snapshot_max_nodes 必须在 1..5000 之间")
    if not 32 <= settings.snapshot_max_chars <= 200000:
        raise ValueError("snapshot_max_chars 必须在 32..200000 之间")
    if settings.settle_timeout <= 0:
        raise ValueError("settle_timeout 必须大于 0")
    if not 0.02 <= settings.settle_quiet <= 2.0:
        raise ValueError("settle_quiet 必须在 0.02..2.0 之间")
    if settings.command_timeout <= 0:
        raise ValueError("command_timeout 必须大于 0")
    return settings


def load_settings(argv: list[str] | None = None) -> Settings:
    parser = argparse.ArgumentParser(prog="desksnap")
    parser.add_argument("--transport", default=os.environ.get("DESKSNAP_TRANSPORT", "http"))
    parser.add_argument("--host", default=os.environ.get("DESKSNAP_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port", type=int, default=_env_int("DESKSNAP_PORT", DEFAULT_PORT)
    )
    parser.add_argument("--path", default=os.environ.get("DESKSNAP_PATH", "/mcp"))
    parser.add_argument(
        "--readonly",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DESKSNAP_READONLY", False),
    )
    parser.add_argument(
        "--allow-coordinates",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DESKSNAP_ALLOW_COORDINATES", False),
    )
    parser.add_argument(
        "--input-mode",
        default=os.environ.get("DESKSNAP_INPUT_MODE", "auto"),
        help="auto（交互桌面用 SendInput，否则窗口消息）/ message（始终窗口消息）/ sendinput（始终物理输入）",
    )
    parser.add_argument("--vision", default=os.environ.get("DESKSNAP_VISION", "auto"))
    parser.add_argument(
        "--snapshot-max-nodes",
        type=int,
        default=_env_int("DESKSNAP_SNAPSHOT_MAX_NODES", 400),
    )
    parser.add_argument(
        "--snapshot-max-chars",
        type=int,
        default=_env_int("DESKSNAP_SNAPSHOT_MAX_CHARS", 12000),
    )
    parser.add_argument(
        "--settle-timeout",
        type=float,
        default=_env_float("DESKSNAP_SETTLE_TIMEOUT", 5.0),
    )
    parser.add_argument(
        "--command-timeout",
        type=float,
        default=_env_float("DESKSNAP_COMMAND_TIMEOUT", 60.0),
    )
    parser.add_argument(
        "--audit",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DESKSNAP_AUDIT", True),
    )
    parser.add_argument(
        "--audit-dir",
        default=os.environ.get("DESKSNAP_AUDIT_DIR", str(PROJECT_ROOT / "var")),
    )
    parser.add_argument(
        "--artifact-dir",
        default=os.environ.get(
            "DESKSNAP_ARTIFACT_DIR", str(PROJECT_ROOT / "var" / "artifacts")
        ),
    )
    parser.add_argument(
        "--allow-apps",
        default=os.environ.get("DESKSNAP_ALLOW_APPS", ""),
        help="逗号分隔的默认 allow_apps 列表（新会话生效）",
    )
    parser.add_argument(
        "--deny-apps",
        default=os.environ.get("DESKSNAP_DENY_APPS", ""),
        help="逗号分隔的默认 deny_apps 列表（新会话生效）",
    )
    args = parser.parse_args(argv)
    allow_apps = tuple(
        item.strip() for item in str(args.allow_apps or "").split(",") if item.strip()
    )
    deny_apps = tuple(
        item.strip() for item in str(args.deny_apps or "").split(",") if item.strip()
    )
    return _validate(
        Settings(
            transport=str(args.transport).strip().lower(),
            host=args.host,
            port=args.port,
            path=args.path,
            readonly=bool(args.readonly),
            allow_coordinates=bool(args.allow_coordinates),
            input_mode=str(args.input_mode).strip().lower(),
            vision=str(args.vision).strip().lower(),
            snapshot_max_nodes=args.snapshot_max_nodes,
            snapshot_max_chars=args.snapshot_max_chars,
            settle_timeout=args.settle_timeout,
            command_timeout=args.command_timeout,
            audit_enabled=bool(args.audit),
            audit_dir=args.audit_dir,
            artifact_dir=args.artifact_dir,
            allow_apps=allow_apps or _env_list("DESKSNAP_ALLOW_APPS"),
            deny_apps=deny_apps or _env_list("DESKSNAP_DENY_APPS"),
        )
    )
