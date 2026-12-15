"""M1 真实桌面冒烟：token 动作闭环（Pattern 优先、fill/type、dialog、stale_ref、settle partial）。

说明：
- WinForms fixture 的 UIA Pattern 路径（ValuePattern / Invoke via helper / Toggle / Selection / dialog）
  在非交互式桌面（RDP 断开/锁屏）下仍可验证；
- 依赖真实键盘/鼠标输入/前台聚焦/计算器的检查在无交互式桌面时会明确 SKIP，并以退出码 2 结束。
"""
from __future__ import annotations

import dataclasses
import subprocess
import sys
import time

from _smoke_common import (
    Reporter,
    close_window,
    find_hwnd_by_title,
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
from desksnap.audit import AuditLogger
from desksnap.sessions import SessionRegistry

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
NON_INTERACTIVE_REASON = "无交互式桌面（会话断开/锁定），无法验证真实键盘/鼠标输入、前台聚焦与计算器"


def _fresh_ref(window_ref: str, needle: str, **query_kwargs) -> tuple[str, dict]:
    snap = server.snapshot(window=window_ref)
    assert snap.get("ok") and snap.get("snapshot"), snap
    return ref_of(snap, needle), snap


def main() -> int:
    registry, desktop = setup_server(["--settle-timeout", "4.0"])
    reporter = Reporter("smoke_m1")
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
        print(
            f"注意：当前按无交互式桌面对待（{reason}）；键鼠兜底走窗口消息降级，UWP 计算器仍标记为 SKIP。\n",
            flush=True,
        )
    fixture_proc = None
    started_pids: list[int] = []
    try:
        fixture_proc, fixture = launch_fixture()
        if fixture is None:
            reporter.fail("fixture 启动", "未找到 DeskSnap Fixture 窗口")
            return reporter.summary()
        wref = fixture["ref"]
        fixture_hwnd = find_hwnd_by_title("DeskSnap Fixture")

        # ---- fixture：fill (ValuePattern) + 校验 ----
        try:
            snap = server.snapshot(window=wref)
            assert snap["ok"] and snap["snapshot"], snap
            name_ref = ref_of(snap, 'edit "Name input"')
            filled = server.fill(ref=name_ref, value="Alice")
            assert filled["ok"] and filled["verified"] is True and filled["via"] == "value", filled
            assert filled["value"] == "Alice" and filled["value_len"] == 5, filled
            einfo = server.element_info(ref=name_ref)
            assert einfo["states"]["value"] == "Alice", einfo["states"]
            reporter.ok("fill(ValuePattern) + verified + element_info 读回")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("fill(ValuePattern) + verified + element_info 读回", exc)

        try:
            waited = server.wait_for(ref=name_ref, state="value", value="Alice", timeout=2.0, poll=0.1)
            assert waited["ok"] and waited["matched"] is True, waited
            reporter.ok("wait_for(ref, state=value)")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("wait_for(ref, state=value)", exc)

        # ---- fixture：click (Invoke Pattern via helper) + diff ----
        try:
            snap = server.snapshot(window=wref)
            greet_ref = ref_of(snap, 'button "Greet"')
            clicked = server.click(ref=greet_ref)
            assert clicked["ok"] and clicked["via"] == "invoke", clicked
            assert clicked["changed"] is True and clicked["partial"] is False, clicked
            updated = clicked["diff"]["updated"]
            assert any("Hello, Alice" in item.get("after", "") for item in updated), clicked.get("diff")
            assert clicked["settle"]["stable"] is True, clicked.get("settle")
            reporter.ok("click(Invoke Pattern) + diff 更新（Greet → Hello, Alice）")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("click(Invoke Pattern) + diff 更新（Greet → Hello, Alice）", exc)

        # ---- fixture：toggle / select / form_state ----
        try:
            snap = server.snapshot(window=wref)
            chk_ref = ref_of(snap, 'checkbox "Agree to terms"')
            toggled = server.toggle(ref=chk_ref)
            assert toggled["ok"] and toggled["via"] == "toggle" and toggled["checked"] == "on", toggled
            reporter.ok("toggle(TogglePattern)")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("toggle(TogglePattern)", exc)
        try:
            snap = server.snapshot(window=wref)
            combo_ref = ref_of(snap, 'combobox "Color"')
            selected = server.select(ref=combo_ref, option="Green")
            assert selected["ok"] and selected["via"] == "value", selected
            fs = server.form_state(window=wref)
            values = {f["name"]: f["value"] for f in fs.get("fields", [])}
            assert values.get("Color") == "Green", values
            assert values.get("Name input") == "Alice", values
            assert any(f["name"] == "Agree to terms" and f["checked"] == "on" for f in fs["fields"]), fs["fields"]
            reporter.ok("select(ValuePattern) + form_state")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("select(ValuePattern) + form_state", exc)

        # ---- fixture：dialog_open (auto_dialog=off) + dialog dismiss ----
        try:
            snap = server.snapshot(window=wref)
            dlg_btn_ref = ref_of(snap, 'button "Open Dialog"')
            opened = server.click(ref=dlg_btn_ref)
            assert opened["ok"] is False and opened["error"]["code"] == "dialog_open", opened
            dlg = opened["error"]["details"]["dialog"]
            assert dlg["type"] == "message_box", dlg
            assert dlg["message"] == "Continue with this action?", dlg
            assert any(b["name"].startswith("否") for b in dlg["buttons"]), dlg["buttons"]
            reporter.ok("dialog_open 错误含 type/message/按钮 token")
            dismissed = server.dialog(action="dismiss")
            assert dismissed["ok"] and dismissed["dialog_action"]["dialog_closed"] is True, dismissed
            assert dismissed["dialog_action"]["via"] == "invoke", dismissed["dialog_action"]
            snap_after = server.snapshot(window=wref)
            assert "Dialog result: No" in snap_after["snapshot"], snap_after["snapshot"]
            reporter.ok("dialog(action=dismiss) 关闭对话框并观测到状态更新")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("dialog_open + dialog(dismiss)", exc)

        # ---- fixture：auto_dialog=accept ----
        try:
            server.session_open(session="auto", auto_dialog="accept")
            auto_list = server.window_list(session="auto")
            auto_win = next(w for w in auto_list["windows"] if "DeskSnap Fixture" in (w.get("title") or ""))
            auto_wref = auto_win["ref"]
            snap = server.snapshot(session="auto", window=auto_wref)
            ref = ref_of(snap, 'button "Open Dialog"')
            auto = server.click(session="auto", ref=ref)
            assert auto["ok"] is True, auto
            assert auto["dialog_action"]["action"] == "accept", auto.get("dialog_action")
            assert auto["dialog_action"]["button"].startswith("是"), auto.get("dialog_action")
            snap_auto = server.snapshot(session="auto", window=auto_wref)
            assert "Dialog result: Yes" in snap_auto["snapshot"], snap_auto["snapshot"]
            server.session_close(session="auto")
            reporter.ok("auto_dialog=accept 自动处理并返回 dialog_action")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("auto_dialog=accept 自动处理并返回 dialog_action", exc)
            try:
                server.session_close(session="auto")
            except Exception:
                pass

        # ---- focus + type/press + hover/scroll（交互桌面用真实键鼠；无交互桌面自动降级为窗口消息） ----
        expected_input_via = "keyboard" if interactive else "message"
        try:
            focused = server.window_focus(window=wref)
            if interactive:
                assert focused["ok"] and focused["focused"] is True and focused["partial"] is False, focused
            else:
                assert focused["ok"] is True and focused["partial"] is True, focused
                assert focused["focused"] is False and focused["headless"] is True, focused
                assert "无交互式桌面" in focused["hint"], focused
            snap = server.snapshot(window=wref)
            notes_ref = ref_of(snap, 'edit "Notes"')
            if interactive:
                cleared = server.fill(ref=notes_ref, value="")
                assert cleared["ok"], cleared
                snap = server.snapshot(window=wref)
                notes_ref = ref_of(snap, 'edit "Notes"')
            typed = server.type_text(ref=notes_ref, text="hello-keyboard")
            assert typed["ok"] and typed["via"] == expected_input_via, typed
            assert typed["text_len"] == len("hello-keyboard"), typed
            fs = server.form_state(window=wref)
            notes_value = next(f["value"] for f in fs["fields"] if f["name"] == "Notes")
            assert notes_value == "hello-keyboard", notes_value
            pressed = server.press(keys="Enter", ref=notes_ref)
            assert pressed["ok"] and pressed["via"] == expected_input_via, pressed
            fs2 = server.form_state(window=wref)
            notes_value2 = next(f["value"] for f in fs2["fields"] if f["name"] == "Notes")
            assert "\n" in (notes_value2 or ""), repr(notes_value2)
            reporter.ok(
                "window_focus + type/press（" + ("真实键盘" if interactive else "窗口消息降级") + "）"
            )
        except Exception as exc:  # noqa: BLE001
            reporter.fail("window_focus + type(真实键盘/窗口消息) + press", exc)
        try:
            snap = server.snapshot(window=wref)
            hover_ref = ref_of(snap, 'button "Greet"')
            hovered = server.hover(ref=hover_ref)
            assert hovered["ok"] and hovered["via"] == ("mouse" if interactive else "message"), hovered
            scrolled = server.scroll(direction="down", amount=300)
            assert scrolled["ok"] and scrolled["via"] == ("wheel" if interactive else "message"), scrolled
            reporter.ok(
                "hover / scroll（" + ("真实鼠标/滚轮" if interactive else "窗口消息降级") + "）"
            )
        except Exception as exc:  # noqa: BLE001
            reporter.fail("hover / scroll", exc)

        # ---- message 输入模式（--input-mode message：交互桌面下也强制窗口消息兜底） ----
        if interactive:
            msg_settings = dataclasses.replace(
                server._settings, input_mode="message", allow_coordinates=True
            )
            msg_registry = SessionRegistry(msg_settings)
            saved_globals = (server._settings, server._registry, server._audit)
            try:
                server._settings = msg_settings
                server._registry = msg_registry
                server._audit = AuditLogger(msg_settings.audit_dir, False)
                listing = server.window_list()
                msg_win = next(w for w in listing["windows"] if "DeskSnap Fixture" in (w.get("title") or ""))
                msg_wref = msg_win["ref"]
                snap = server.snapshot(window=msg_wref)
                assert snap["ok"] and snap["snapshot"], snap
                name_ref = ref_of(snap, 'edit "Name input"')
                typed = server.type_text(ref=name_ref, text="msg-mode")
                assert typed["ok"] and typed["via"] == "message", typed
                einfo = server.element_info(ref=name_ref)
                assert "msg-mode" in (einfo["states"]["value"] or ""), einfo["states"]
                pressed = server.press(keys="End", ref=name_ref)
                assert pressed["ok"] and pressed["via"] == "message", pressed
                hovered = server.hover(ref=name_ref)
                assert hovered["ok"] and hovered["via"] == "message", hovered
                scrolled = server.scroll(direction="down", amount=200)
                assert scrolled["ok"] and scrolled["via"] == "message", scrolled
                rect = einfo["rect"]
                cx = int(rect["x"] + rect["width"] / 2)
                cy = int(rect["y"] + rect["height"] / 2)
                clicked = server.click_at(x=cx, y=cy)
                assert clicked["ok"] and clicked["via"] == "message", clicked
                reporter.ok("message 输入模式（窗口消息 type/press/hover/scroll/click_at）")
            except Exception as exc:  # noqa: BLE001
                reporter.fail("message 输入模式（窗口消息 type/press/hover/scroll/click_at）", exc)
            finally:
                try:
                    msg_registry.close_all()
                except Exception:
                    pass
                server._settings, server._registry, server._audit = saved_globals

        # ---- settle 超时返回 partial（用极短 settle_timeout 触发） ----
        try:
            snap = server.snapshot(window=wref)
            reset_ref = ref_of(snap, 'button "Reset"')
            original_settings = server._settings
            server._settings = dataclasses.replace(original_settings, settle_timeout=0.05, settle_quiet=0.5)
            try:
                timed = server.click(ref=reset_ref)
            finally:
                server._settings = original_settings
            assert timed["ok"] is True, timed
            assert timed["partial"] is True and timed["settle"]["timed_out"] is True, timed
            reporter.ok("settle 超时返回 partial:true（不硬失败）")
            time.sleep(2.5)  # 等后台 helper 完成 Reset 的 Invoke，避免影响后续观测
        except Exception as exc:  # noqa: BLE001
            reporter.fail("settle 超时返回 partial:true（不硬失败）", exc)

        # ---- 关闭窗口后旧 ref → stale_ref + 最新快照 ----
        try:
            snap = server.snapshot(window=wref)
            old_ref = ref_of(snap, 'button "Greet"')
            assert fixture_hwnd, "无法定位 fixture HWND"
            assert close_window(fixture_hwnd), "PostMessage WM_CLOSE 失败"
            gone = wait_until(
                lambda: all(
                    w.get("ref") != wref for w in server.window_list().get("windows", [])
                ),
                timeout=5.0,
                interval=0.2,
            )
            assert gone, "fixture 窗口未关闭"
            stale = server.click(ref=old_ref)
            assert stale["ok"] is False and stale["error"]["code"] == "stale_ref", stale
            assert "snapshot" in stale["error"]["details"], stale["error"]
            reporter.ok("关闭窗口后旧 ref 返回 stale_ref 并附带最新快照快照字段")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("关闭窗口后旧 ref 返回 stale_ref 并附带最新快照快照字段", exc)

        # ---- Notepad：app_launch + fill（任意桌面）；type 真实键盘（交互式） ----
        try:
            launched = server.app_launch(target="notepad.exe", wait_timeout=10.0)
            assert launched["ok"] and launched["window"], launched
            assert launched["partial"] is False, launched
            np_win = launched["window"]
            started_pids.append(np_win["pid"])
            time.sleep(0.8)
            np_snap = server.snapshot(window=np_win["ref"])
            assert np_snap["ok"] and np_snap["snapshot"], np_snap
            q = server.query(window=np_win["ref"], control_type="document")
            if not q.get("results"):
                q = server.query(window=np_win["ref"], control_type="edit")
            assert q["ok"] and q["results"], q
            editor_ref = q["results"][0]["ref"]
            filled = server.fill(ref=editor_ref, value="hello desksnap")
            assert filled["ok"] and filled["verified"] is True, filled
            assert filled["value"] == "hello desksnap", filled
            einfo = server.element_info(ref=editor_ref)
            assert einfo["states"]["value"] == "hello desksnap", einfo["states"]
            reporter.ok("notepad app_launch + fill verified=true + 读回值")
            if interactive:
                server.window_focus(window=np_win["ref"])
                server.snapshot(window=np_win["ref"])
                q2 = server.query(window=np_win["ref"], control_type="document")
                if not q2.get("results"):
                    q2 = server.query(window=np_win["ref"], control_type="edit")
                editor_ref2 = q2["results"][0]["ref"]
                moved = server.press(keys="Ctrl+End", ref=editor_ref2)
                assert moved["ok"] and moved["via"] == "keyboard", moved
                typed = server.type_text(text=" + typed")
                assert typed["ok"] and typed["via"] == "keyboard", typed
                einfo2 = server.element_info(ref=editor_ref2)
                assert einfo2["states"]["value"] == "hello desksnap + typed", einfo2["states"]
                reporter.ok("notepad type(真实键盘) 并读回值")
            else:
                # 无交互桌面：同一工具调用在自动降级下走窗口消息（WM_GETTEXT/WM_SETTEXT/WM_KEYDOWN）
                q2 = server.query(window=np_win["ref"], control_type="document")
                if not q2.get("results"):
                    q2 = server.query(window=np_win["ref"], control_type="edit")
                editor_ref2 = q2["results"][0]["ref"]
                moved = server.press(keys="Ctrl+End", ref=editor_ref2)
                assert moved["ok"] and moved["via"] == "message", moved
                typed = server.type_text(ref=editor_ref2, text=" + typed")
                assert typed["ok"] and typed["via"] == "message", typed
                einfo2 = server.element_info(ref=editor_ref2)
                assert einfo2["states"]["value"] == "hello desksnap + typed", einfo2["states"]
                reporter.ok("notepad type（窗口消息降级）并读回值")
        except Exception as exc:  # noqa: BLE001
            reporter.fail("notepad app_launch + fill/type", exc)

        # ---- Calculator：仅用 token 完成 1 + 2 = 3（无交互桌面下 UWP 可能被挂起，第一层不覆盖） ----
        if not interactive:
            reporter.skip(
                "calculator 1+2=3（token 动作闭环）",
                "UWP 计算器在无交互桌面下会被系统挂起（UIA 树为空）；第一层窗口消息降级不覆盖 UWP 挂起，需要 console/虚拟显示会话保持 Active（第二层）",
            )
        else:
            try:
                launched = server.app_launch(target="calc.exe", wait_timeout=12.0)
                assert launched["ok"], launched
                assert launched["window"] is not None or launched.get("partial"), launched

                def find_calc():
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

                calc_win = wait_until(find_calc, timeout=12.0, interval=0.4)
                if calc_win is None:
                    raise AssertionError("未找到可访问的计算器窗口（UIA 树为空，可能被系统挂起）")
                started_pids.append(calc_win["pid"])
                crefs = calc_win["ref"]
                server.window_focus(window=crefs)

                def btn(aid: str) -> str:
                    res = server.query(window=crefs, automation_id=aid, exact=True, visible_only=False)
                    assert res["ok"] and res["results"], (aid, res)
                    return res["results"][0]["ref"]

                clear_btn = server.query(window=crefs, automation_id="clearButton", exact=True, visible_only=False)
                if clear_btn.get("ok") and clear_btn.get("results"):
                    server.click(ref=clear_btn["results"][0]["ref"])
                for aid in ("num1Button", "plusButton", "num2Button", "equalButton"):
                    r = server.click(ref=btn(aid))
                    assert r["ok"], (aid, r)
                time.sleep(0.4)
                snap_calc = server.snapshot(window=crefs)
                assert snap_calc["ok"], snap_calc
                disp = server.query(window=crefs, automation_id="CalculatorResults", exact=True, visible_only=False)
                assert disp["ok"] and disp["results"], disp
                shown = str(disp["results"][0].get("name") or "") + " " + str(disp["results"][0].get("value") or "")
                assert "3" in shown, {"display": disp["results"][0], "snapshot": snap_calc["snapshot"][:600]}
                reporter.ok("calculator 仅用 token 完成 1+2=3 并校验显示文本")
            except Exception as exc:  # noqa: BLE001
                reporter.fail("calculator 仅用 token 完成 1+2=3 并校验显示文本", exc)
        return reporter.summary()
    finally:
        kill_new_processes({"notepad.exe", "CalculatorApp.exe"}, before_app_pids)
        if fixture_proc is not None:
            kill_tree(fixture_proc.pid)
        teardown_server(registry)


if __name__ == "__main__":
    raise SystemExit(main())

