"""Shared helpers for real-desktop smoke scripts (not part of the desksnap package)."""
from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from desksnap import inputs, server  # noqa: E402
from desksnap.audit import AuditLogger  # noqa: E402
from desksnap.config import load_settings  # noqa: E402
from desksnap.sessions import SessionRegistry  # noqa: E402

FIXTURE_SCRIPT = ROOT / "scripts" / "fixture_winforms.ps1"
FIXTURE_TITLE = "DeskSnap Fixture"


class Reporter:
    def __init__(self, name: str) -> None:
        self.name = name
        self.passed: list[str] = []
        self.failed: list[str] = []
        self.skipped: list[str] = []
        self.skip_reasons: dict[str, str] = {}

    def ok(self, name: str) -> None:
        self.passed.append(name)
        print(f"[PASS] {name}", flush=True)

    def fail(self, name: str, detail: object = "") -> None:
        self.failed.append(name)
        print(f"[FAIL] {name}: {detail}", flush=True)

    def skip(self, name: str, reason: str) -> None:
        self.skipped.append(name)
        self.skip_reasons[name] = reason
        print(f"[SKIP] {name}: {reason}", flush=True)

    def summary(self) -> int:
        print(
            f"\n{self.name} 汇总：PASS={len(self.passed)} FAIL={len(self.failed)} SKIP={len(self.skipped)}",
            flush=True,
        )
        if self.failed:
            print("RESULT: FAIL", flush=True)
            return 1
        if self.skipped:
            reasons = "; ".join(sorted({r for r in self.skip_reasons.values()}))
            print(f"RESULT: SKIPPED/PARTIAL — 跳过原因：{reasons}", flush=True)
            print("注意：以上 SKIP 项未验证，不代表通过。", flush=True)
            return 2
        print("RESULT: PASS", flush=True)
        return 0


def setup_server(argv: list[str] | None = None) -> tuple[SessionRegistry, dict]:
    inputs.enable_dpi_awareness()
    args = list(argv or []) + ["--no-audit"]
    settings = load_settings(args)
    registry = SessionRegistry(settings)
    server._settings = settings
    server._registry = registry
    server._audit = AuditLogger(settings.audit_dir, False)
    return registry, inputs.desktop_state()


def force_headless(registry: SessionRegistry, session: str = "default") -> None:
    """Smoke helper: simulate a disconnected desktop by forcing desktop_interactive() -> False."""
    actor = registry.get(session, "read")
    actor.call(lambda: setattr(actor.backend, "desktop_interactive", lambda: False))


def teardown_server(registry: SessionRegistry) -> None:
    try:
        registry.close_all()
    except Exception as exc:  # noqa: BLE001
        print(f"关闭会话失败：{exc}", flush=True)


def ref_of(snapshot_payload: dict, needle: str) -> str:
    for line in (snapshot_payload.get("snapshot") or "").splitlines():
        if needle in line:
            return line.split("[")[1].split("]")[0]
    raise AssertionError(f"快照中未找到 {needle!r}:\n{snapshot_payload.get('snapshot')}")


def wait_until(fn, timeout: float = 10.0, interval: float = 0.2):
    deadline = time.time() + timeout
    while True:
        value = fn()
        if value:
            return value
        if time.time() >= deadline:
            return None
        time.sleep(interval)


def kill_tree(pid: int) -> None:
    try:
        import psutil

        proc = psutil.Process(pid)
        children = proc.children(recursive=True)
        for child in children:
            try:
                child.kill()
            except Exception:
                pass
        proc.kill()
    except Exception:
        pass


def launch_fixture() -> tuple[subprocess.Popen | None, dict | None]:
    proc = subprocess.Popen(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-STA",
            "-File",
            str(FIXTURE_SCRIPT),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def find():
        listing = server.window_list()
        if not listing.get("ok"):
            return None
        for item in listing.get("windows", []):
            if FIXTURE_TITLE in (item.get("title") or ""):
                return item
        return None

    window = wait_until(find, timeout=10.0, interval=0.25)
    if window is None:
        kill_tree(proc.pid)
        return None, None
    return proc, window


def process_pids(names: set[str]) -> set[int]:
    """Snapshot PIDs whose process name is in names (case-insensitive)."""
    wanted = {name.casefold() for name in names}
    pids: set[int] = set()
    try:
        import psutil

        for proc in psutil.process_iter(["pid", "name"]):
            name = (proc.info.get("name") or "").casefold()
            if name in wanted:
                pids.add(int(proc.info["pid"]))
    except Exception:
        pass
    return pids


def kill_new_processes(names: set[str], before_pids: set[int]) -> list[int]:
    """Kill only processes started after the snapshot (safe for user's existing apps)."""
    killed: list[int] = []
    for pid in process_pids(names) - set(before_pids):
        kill_tree(pid)
        killed.append(pid)
    return killed


def find_hwnd_by_title(title: str) -> int:
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.restype = wintypes.HWND
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        return int(user32.FindWindowW(None, title) or 0)
    except Exception:
        return 0


def close_window(hwnd: int) -> bool:
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        WM_CLOSE = 0x0010
        return bool(user32.PostMessageW(int(hwnd), WM_CLOSE, 0, 0))
    except Exception:
        return False


def ensure_snapshot_assertions(reporter: Reporter, name: str, payload: dict) -> None:
    try:
        assert payload.get("ok") is True, payload.get("error")
        text = payload.get("snapshot") or ""
        assert "[w" in text and "[e" in text, "快照缺少 [wN]/[eN] token"
        assert payload.get("interactive_count", 0) > 0, "interactive_count 应大于 0"
        blob = str(payload).casefold()
        assert "rect" not in blob, "快照输出疑似包含 rect"
        assert "width" not in blob and "height" not in blob, "快照输出疑似包含几何字段"
        reporter.ok(name)
    except AssertionError as exc:
        reporter.fail(name, exc)
