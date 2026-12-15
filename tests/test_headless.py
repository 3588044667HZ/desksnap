from __future__ import annotations

from desksnap import server

from fake_backend import FakeNode as N


def _ref(snapshot_payload, needle):
    for line in snapshot_payload["snapshot"].splitlines():
        if needle in line:
            return line.split("[")[1].split("]")[0]
    raise AssertionError(f"no line matching {needle!r} in:\n{snapshot_payload['snapshot']}")


def test_headless_click_message_fallback(wire, fake):
    fake.interactive = False
    plain = N("button", "无模式按钮", rect=(10, 10, 80, 30), native_hwnd=7001)
    no_hwnd = N("button", "无句柄按钮", rect=(10, 50, 80, 30))
    fake.add_window("无交互", [plain, no_hwnd])
    snap = server.snapshot()
    res = server.click(ref=_ref(snap, 'button "无模式按钮"'))
    assert res["ok"] is True, res
    assert res["via"] == "message"
    assert fake.message_clicks == [(plain, "left", 1)]
    assert fake.focus_calls == 0
    assert fake.clicks == []
    res2 = server.click(ref=_ref(snap, 'button "无句柄按钮"'))
    assert res2["ok"] is False
    assert res2["error"]["code"] == "not_actionable"
    assert res2["error"]["details"]["reason"] == "not_focusable"
    assert res2["error"]["hint"]
    # right click / double click also route to message fallback
    res3 = server.click(ref=_ref(snap, 'button "无模式按钮"'), button="right")
    assert res3["via"] == "message"
    assert fake.message_clicks[-1] == (plain, "right", 1)
    res4 = server.click(ref=_ref(snap, 'button "无模式按钮"'), count=2)
    assert res4["via"] == "message"
    assert fake.message_clicks[-1] == (plain, "left", 2)


def test_headless_click_pattern_failure_falls_to_message(wire, fake):
    fake.interactive = False
    button = N(
        "button",
        "失败按钮",
        patterns=["invoke"],
        fail_invoke=True,
        native_hwnd=7011,
        rect=(10, 10, 80, 30),
    )
    fake.add_window("回退", [button])
    snap = server.snapshot()
    res = server.click(ref=_ref(snap, 'button "失败按钮"'))
    assert res["ok"] is True
    assert res["via"] == "message"
    assert fake.message_clicks == [(button, "left", 1)]
    assert fake.focus_calls == 0


def test_headless_type_and_press_via_messages(wire, fake):
    fake.interactive = False
    edit = N(
        "edit",
        "备注",
        value="",
        patterns=["value"],
        native_hwnd=8001,
        rect=(10, 10, 120, 24),
    )
    no_hwnd_edit = N("edit", "无句柄", value="", patterns=["value"], rect=(10, 40, 120, 24))
    button = N("button", "按钮", patterns=["invoke"], native_hwnd=8002, rect=(10, 70, 80, 30))
    fake.add_window("无交互输入", [edit, no_hwnd_edit, button])
    snap = server.snapshot()
    res = server.type_text(ref=_ref(snap, "备注"), text="abc")
    assert res["ok"] is True, res
    assert res["via"] == "message"
    assert res["text_len"] == 3
    assert fake.message_typed == [(edit, "abc")]
    assert edit.value == "abc"
    assert fake.focused == []
    assert res["changed"] is True
    info = server.element_info(ref=_ref(snap, "备注"))
    assert info["states"]["value"] == "abc"
    res2 = server.press(keys="Enter", ref=_ref(snap, "备注"))
    assert res2["ok"] is True and res2["via"] == "message"
    assert fake.message_keys == [(edit, "Enter")]
    assert edit.value == "abc\r\n"
    assert fake.enter_count == 0  # edit/document Enter inserts newline instead of posting VK_RETURN
    res_submit = server.type_text(ref=_ref(snap, "备注"), text="d", submit=True)
    assert res_submit["ok"] is True and res_submit["via"] == "message"
    assert edit.value == "abc\r\nd\r\n"
    assert fake.message_keys[-1] == (edit, "Enter")
    assert fake.enter_count == 0
    # missing HWND / missing ref are clean capability errors
    res_no_hwnd = server.type_text(ref=_ref(snap, "无句柄"), text="x")
    assert res_no_hwnd["error"]["code"] == "not_actionable"
    assert res_no_hwnd["error"]["details"]["reason"] == "not_focusable"
    res_no_ref = server.type_text(text="x")
    assert res_no_ref["error"]["code"] == "not_actionable"
    assert res_no_ref["error"]["details"]["reason"] == "not_focusable"
    res_press_no_ref = server.press(keys="Enter")
    assert res_press_no_ref["error"]["code"] == "not_actionable"
    assert res_press_no_ref["error"]["details"]["reason"] == "not_focusable"
    res_press_no_hwnd = server.press(
        keys="Enter", ref=_ref(snap, 'edit "无句柄"')
    )
    assert res_press_no_hwnd["error"]["code"] == "not_actionable"


def test_headless_fill_message_fallback(wire, fake):
    fake.interactive = False
    raising = N(
        "edit",
        "外置编辑",
        value="旧值",
        patterns=["value"],
        value_set_raises=True,
        native_hwnd=9001,
        rect=(10, 10, 120, 24),
    )
    no_hwnd = N(
        "edit",
        "无句柄编辑",
        value="",
        patterns=["value"],
        value_set_raises=True,
        rect=(10, 40, 120, 24),
    )
    fake.add_window("消息填充", [raising, no_hwnd])
    snap = server.snapshot()
    res = server.fill(ref=_ref(snap, 'edit "外置编辑"'), value="新值")
    assert res["ok"] is True, res
    assert res["via"] == "message"
    assert res["verified"] is True
    assert res["value"] == "新值"
    assert raising.value == "新值"
    assert fake.message_values == [(raising, "新值")]
    assert fake.focused == []
    assert fake.keys == []
    res2 = server.fill(ref=_ref(snap, 'edit "无句柄编辑"'), value="x")
    assert res2["ok"] is False
    assert res2["error"]["code"] == "not_actionable"
    assert res2["error"]["details"]["reason"] == "not_focusable"


def test_headless_select_hover_scroll(wire, fake):
    fake.interactive = False
    options = ["Red", "Green", "Blue"]
    state = {"i": 0}

    def arrow(_backend, key, node):
        if key != "down":
            return
        state["i"] = (state["i"] + 1) % len(options)
        combo.value = options[state["i"]]

    combo = N(
        "combobox",
        "只读颜色",
        value="Red",
        patterns=["value"],
        is_readonly=True,
        native_hwnd=5501,
        rect=(10, 10, 100, 24),
    )
    container = N("custom", "普通区", patterns=[], native_hwnd=5502, rect=(10, 40, 200, 100))
    no_hwnd_btn = N("button", "无句柄", rect=(10, 150, 80, 30))
    fake.add_window("消息动作", [combo, container, no_hwnd_btn], pid=2000)
    fake.on_arrow = arrow
    snap = server.snapshot()
    selected = server.select(ref=_ref(snap, 'combobox "只读颜色"'), option="Blue")
    assert selected["ok"] is True, selected
    assert selected["via"] == "message"
    assert combo.value == "Blue"
    assert fake.message_keys == [(combo, "Down"), (combo, "Down")]
    assert fake.focused == []
    scrolled = server.scroll(ref=_ref(snap, 'custom "普通区"'), direction="down", amount=300)
    assert scrolled["ok"] is True and scrolled["via"] == "message"
    assert fake.message_scrolls[-1] == (container, "down", 300)
    scrolled_window = server.scroll(direction="up", amount=200)
    assert scrolled_window["ok"] is True and scrolled_window["via"] == "message"
    assert fake.message_scrolls[-1] == (None, "up", 200)
    hovered = server.hover(ref=_ref(snap, 'custom "普通区"'))
    assert hovered["ok"] is True and hovered["via"] == "message"
    assert fake.message_moves == [container]
    hover_no = server.hover(ref=_ref(snap, 'button "无句柄"'))
    assert hover_no["error"]["code"] == "not_actionable"
    assert hover_no["error"]["details"]["reason"] == "not_focusable"
    assert fake.focus_calls == 0


def test_headless_click_at_uses_message_route(wire_factory, fake):
    fake.interactive = False
    fake.add_window("窗口", [N("button", "A", patterns=["invoke"])])
    wire_factory(allow_coordinates=True)
    result = server.click_at(x=50, y=60)
    assert result["ok"] is True, result
    assert result["via"] == "message"
    assert fake.clicks == [(50, 60, "left", 1)]
    assert fake.focus_calls == 0


def test_headless_window_focus_logical_partial_and_tokens_stay_valid(wire, fake):
    fake.interactive = False
    win_a = fake.add_window("窗口A", [N("button", "A", patterns=["invoke"])], pid=1, process="a.exe")
    fake.add_window("窗口B", [N("button", "B", patterns=["invoke"])], pid=2, process="b.exe")
    fake.foreground_id = win_a.window_id
    listing = server.window_list()
    assert [w["ref"] for w in listing["windows"]] == ["w1", "w2"]
    snap = server.snapshot(window="w1")
    ref_a = _ref(snap, 'button "A"')
    focused = server.window_focus(window="w2")
    assert focused["ok"] is True, focused
    assert focused["focused"] is False
    assert focused["partial"] is True
    assert focused["headless"] is True
    assert focused["window"]["ref"] == "w2"
    assert "无交互式桌面" in focused["hint"]
    assert fake.foreground_id == win_a.window_id
    assert fake.focus_calls == 0
    # no foreground change -> no generation bump -> old token still valid
    clicked = server.click(ref=ref_a)
    assert clicked["ok"] is True
    assert clicked["via"] == "invoke"


def test_headless_settle_and_diff_observe_target_window(wire, fake):
    fake.interactive = False
    fake.add_window(
        "前台窗口",
        [N("button", "A", patterns=["invoke"])],
        pid=1,
        process="a.exe",
    )
    label = N("text", "0", automation_id="display", rect=(10, 10, 100, 20))
    button = N(
        "button",
        "加一",
        automation_id="inc",
        patterns=["invoke"],
        rect=(10, 40, 80, 30),
    )

    def inc(backend, _node):
        label.name = str(int(label.name) + 1)

    button.on_invoke = inc
    fake.add_window("目标窗口", [label, button], pid=2, process="b.exe")
    fake.foreground_id = fake.windows[101].window_id
    listing = server.window_list()
    w2 = next(w["ref"] for w in listing["windows"] if w["title"] == "目标窗口")
    snap = server.snapshot(window=w2)
    ref = _ref(snap, 'button "加一"')
    result = server.click(ref=ref)
    assert result["ok"] is True, result
    assert result["via"] == "invoke"
    assert result["window"]["ref"] == w2
    assert result["window"]["title"] == "目标窗口"
    assert result["diff"]["counts"]["updated"] == 1
    assert 'text "1"' in result["diff"]["updated"][0]["after"]
    assert result["diff"]["window_changed"] is False
    assert result["settle"]["timed_out"] is False


def test_headless_dialog_flow(wire, fake):
    fake.interactive = False
    status = N("text", "状态: 就绪", automation_id="lblStatus", rect=(10, 80, 200, 20))

    def open_dialog(backend, _node):
        window = backend.windows[backend.foreground_id]
        backend.open_dialog(
            window,
            title="确认操作",
            message="确定要继续吗？",
            buttons=("是(Y)", "否(N)"),
            on_close=lambda _b, label: setattr(status, "name", f"对话框结果: {label}"),
        )

    opener = N(
        "button",
        "打开对话框",
        patterns=["invoke"],
        native_hwnd=7111,
        on_invoke=open_dialog,
        rect=(10, 10, 100, 30),
    )
    fake.add_window("确认应用", [opener, status], pid=3000, process="dialog.exe")
    snap = server.snapshot()
    opened = server.click(ref=_ref(snap, 'button "打开对话框"'))
    assert opened["ok"] is False and opened["error"]["code"] == "dialog_open"
    dialog = opened["error"]["details"]["dialog"]
    assert dialog["message"] == "确定要继续吗？"
    dismissed = server.dialog(action="dismiss")
    assert dismissed["ok"] is True, dismissed
    assert dismissed["dialog_action"]["via"] == "invoke"
    assert status.name == "对话框结果: 否(N)"
    assert "对话框结果: 否(N)" in dismissed.get("snapshot", "")
    assert fake.focus_calls == 0


def test_force_message_mode_while_interactive(wire, fake):
    fake.force_message = True
    plain = N("button", "无模式按钮", rect=(10, 10, 80, 30), native_hwnd=6001)
    edit = N("edit", "备注", value="", patterns=["value"], native_hwnd=6002, rect=(10, 50, 120, 24))
    fake.add_window("消息模式", [plain, edit])
    snap = server.snapshot()
    clicked = server.click(ref=_ref(snap, 'button "无模式按钮"'))
    assert clicked["ok"] is True and clicked["via"] == "message"
    assert fake.message_clicks == [(plain, "left", 1)]
    assert fake.focus_calls == 0 and fake.clicks == []
    typed = server.type_text(ref=_ref(snap, 'edit "备注"'), text="hi")
    assert typed["ok"] is True and typed["via"] == "message"
    assert edit.value == "hi"
    assert fake.focused == []
    # desktop is still interactive, so window_focus uses the physical path
    focused = server.window_focus(window="w1")
    assert focused["ok"] is True and focused["focused"] is True
    assert fake.focus_calls == 1
