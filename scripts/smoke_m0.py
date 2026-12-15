"""M0 真实桌面冒烟：只读 UIA 核心（window_list/snapshot/query/element_info/focus/策略）。

无交互式桌面（如 RDP 断开/锁屏）时会明确输出 SKIP 并以退出码 2 结束，不会假装通过。
"""
from __future__ import annotations

import subprocess
import sys
import time

from _smoke_common import (
    Reporter,
    close_window,
    ensure_snapshot_assertions,
    force_headless,
    kill_new_processes,
    kill_tree,
    launch_fixture,
    process_pids,
    ref_of,
    setup_server,
    teardown_server,
    wait_until,
)
from desksnap import server

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
NON_INTERACTIVE_REASON = "无交互式桌面（会话断开/锁定），无法验证前台聚焦与 UIA 输入"


def find_window(predicate, timeout=10.0):
    def check():
        listing = server.window_list(include_minimized=True)
        if not listing.get("ok"):
            return None
        for item in listing.get("windows", []):
            if predicate(item):
                return item
        return None

    return wait_until(check, timeout=timeout, interval=0.25)


def main() -> int:
    registry, desktop = setup_server(["--settle-timeout", "3.0"])
    reporter = Reporter("smoke_m0")
    before_app_pids = process_pids({"notepad.exe", "CalculatorApp.exe"})
    simulate_headless = "--simulate-headless" in sys.argv
    if simulate_headless:
        force_headless(registry)
        interactive = False
        reason = "smoke --simulate-headless（模拟无交互桌面，仅替换 desktop_interactive 判定）"
    else:
        interactive = bool(desktop.get("interactive"))
        reason = desktop.get("reason") or NON_INTERACTIVE_REASON
    if not interactive:
        print(f"注意：当前按无交互式桌面对待（{reason}）；运行第一层窗口消息降级检查。\n", flush=True)
    fixture_proc = None
    started_pids: list[int] = []
    try:
        # 1. version / health / desktop_info
        try:
            v = server.version()
            assert v["ok"] and v["name"] == "desksnap" and v["version"], v
            reporter.ok("version")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("version", exc)
        try:
            h = server.health()
            assert h["ok"] and h["backend"] == "windows_uia", h.get("error") or h.get("backend")
            assert h["uia_available"] is True, h.get("uia_error")
            print(f"  health: dpi={h.get('dpi_awareness')} elevated={h.get('elevated')} "
                  f"desktop_interactive={h.get('desktop_interactive')} monitors={len(h.get('monitors') or [])}", flush=True)
            reporter.ok("health")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("health", exc)
        try:
            d = server.desktop_info()
            assert d["ok"] is True, d.get("error")
            assert isinstance(d.get("window_count"), int)
            print(f"  desktop_info: window_count={d['window_count']} foreground={(d.get('foreground') or {}).get('title')!r} "
                  f"desktop_interactive={d.get('desktop_interactive')}", flush=True)
            reporter.ok("desktop_info")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("desktop_info", exc)

        # 2. fixture app (WinForms) — 真实 UIA 树读取
        fixture_proc, fixture = launch_fixture()
        if fixture is None:
            reporter.fail("window_list + fixture launch", "未找到 DeskSnap Fixture 窗口")
            return reporter.summary()
        reporter.ok("window_list")
        wref = fixture["ref"]
        try:
            snap = server.snapshot(window=wref)
            ensure_snapshot_assertions(reporter, "snapshot(fixture) 语义文本与 token", snap)
            assert "Name input" in snap["snapshot"] and "Greet" in snap["snapshot"], snap["snapshot"][:400]
        except Exception as exc:  # noqa: BLE001
            reporter.fail("snapshot(fixture) 语义文本与 token", exc)
            snap = {"snapshot": ""}
        try:
            q = server.query(window=wref, text="Greet", control_type="button")
            assert q["ok"] and q["results"], q
            ref = q["results"][0]["ref"]
            einfo = server.element_info(ref=ref)
            assert einfo["ok"] and einfo["role"] == "button", einfo
            assert "rect" in einfo and einfo["rect"]["width"] > 0, einfo
            assert "invoke" in einfo["patterns"], einfo["patterns"]
            reporter.ok("query + element_info")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("query + element_info", exc)
        try:
            wf = server.wait_for(window_title_contains="DeskSnap Fixture", timeout=3.0)
            assert wf["ok"] and wf["matched"] is True, wf
            reporter.ok("wait_for(window_title_contains)")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("wait_for(window_title_contains)", exc)

        # 3. 安全默认：click_at 默认禁用、readonly 会话禁止动作
        try:
            result = server.click_at(x=10, y=10)
            assert result["ok"] is False and result["error"]["code"] == "policy_blocked", result
            reporter.ok("click_at 默认 policy_blocked")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("click_at 默认 policy_blocked", exc)
        try:
            server.session_open(session="ro", readonly=True)
            ro_list = server.window_list(session="ro")
            ro_win = next(w for w in ro_list["windows"] if "DeskSnap Fixture" in (w.get("title") or ""))
            ro_snap = server.snapshot(session="ro", window=ro_win["ref"])
            assert ro_snap["ok"] and ro_snap["snapshot"], ro_snap
            ro_ref = ref_of(ro_snap, 'button "Reset"') if 'button "Reset"' in ro_snap["snapshot"] else ref_of(ro_snap, "button")
            blocked = server.click(session="ro", ref=ro_ref)
            assert blocked["ok"] is False and blocked["error"]["code"] == "forbidden", blocked
            server.session_close(session="ro")
            reporter.ok("readonly 会话禁止动作")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("readonly 会话禁止动作", exc)

        # 4. 聚焦（交互桌面切前台；无交互桌面返回逻辑选中 + partial）+ 记事本/计算器快照
        try:
            focused = server.window_focus(window=wref)
            if interactive:
                assert focused["ok"] and focused["focused"] is True and focused["partial"] is False, focused
                reporter.ok("window_focus(前台切换)")
            else:
                assert focused["ok"] is True, focused
                assert focused["focused"] is False and focused["partial"] is True, focused
                assert focused["headless"] is True and "无交互式桌面" in focused["hint"], focused
                reporter.ok("window_focus(无交互桌面逻辑选中 + partial)")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("window_focus", exc)
        # Notepad：Win32 记事本在无交互桌面下仍可读 UIA
        try:
            subprocess.Popen(
                ["notepad.exe"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            np_win = find_window(lambda w: "notepad" in (w.get("app") or "").lower(), timeout=8.0)
            if np_win is None:
                raise AssertionError("未检测到记事本窗口")
            started_pids.append(np_win["pid"])
            if interactive:
                server.window_focus(window=np_win["ref"])
            time.sleep(0.8)
            np_snap = server.snapshot(window=np_win["ref"])
            if (
                not interactive
                and np_snap.get("ok") is True
                and (np_snap.get("diagnostics") or {}).get("reason") in ("no_uia_nodes", "all_offscreen")
            ):
                reporter.skip(
                    "notepad 快照",
                    "无交互桌面下该记事本 UIA 树为空（可能是 UWP/挂起版本）："
                    + str((np_snap.get("diagnostics") or {}).get("reason")),
                )
            else:
                ensure_snapshot_assertions(reporter, "notepad 快照", np_snap)
        except Exception as exc:  # noqa: BLE001
            reporter.fail("notepad 快照", exc)
        # Calculator：UWP 应用在无交互桌面下可能被系统挂起（第一层软件降级无法恢复，需要第二层保持会话 Active）
        if not interactive:
            reporter.skip(
                "calculator 快照",
                "UWP 计算器在无交互桌面下会被系统挂起（UIA 树为空）；第一层窗口消息降级不覆盖 UWP 挂起，需要 console/虚拟显示会话保持 Active（第二层）",
            )
        else:
            try:
                subprocess.Popen(
                    ["calc.exe"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )

                def calc_ready():
                    listing = server.window_list()
                    for w in listing.get("windows", []):
                        title = w.get("title") or ""
                        app = (w.get("app") or "").lower()
                        if not ("计算器" in title or "Calculator" in title or app.startswith("calculator")):
                            continue
                        probe = server.query(window=w["ref"], automation_id="num1Button", exact=True, visible_only=False)
                        if probe.get("ok") and probe.get("matched", 0) > 0:
                            return w
                    return None

                calc_win = wait_until(calc_ready, timeout=12.0, interval=0.4)
                if calc_win is None:
                    raise AssertionError("未找到可访问的计算器窗口/num1Button（UIA 树为空）")
                started_pids.append(calc_win["pid"])
                server.window_focus(window=calc_win["ref"])
                calc_snap = server.snapshot(window=calc_win["ref"])
                ensure_snapshot_assertions(reporter, "calculator 快照", calc_snap)
            except Exception as exc:  # noqa: BLE001
                reporter.fail("calculator 快照", exc)
        return reporter.summary()
    finally:
        kill_new_processes({"notepad.exe", "CalculatorApp.exe"}, before_app_pids)
        if fixture_proc is not None:
            kill_tree(fixture_proc.pid)
        teardown_server(registry)


if __name__ == "__main__":
    raise SystemExit(main())

