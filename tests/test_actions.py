from __future__ import annotations

import json
import subprocess
import sys
import threading
import time

from desksnap import server
from desksnap.backends.base import Rect

from fake_backend import FakeNode as N


def _ref(snapshot_payload, needle):
    for line in snapshot_payload["snapshot"].splitlines():
        if needle in line:
            return line.split("[")[1].split("]")[0]
    raise AssertionError(f"no line matching {needle!r} in:\n{snapshot_payload['snapshot']}")


def _text_window(fake, callback=None, *, title="计数器", process="calc.exe"):
    label = N("text", "0", automation_id="display", rect=(10, 10, 100, 20))
    button = N(
        "button",
        "加一",
        automation_id="incBtn",
        patterns=["invoke"],
        rect=(10, 40, 80, 30),
        on_invoke=callback,
    )
    window = fake.add_window(title, [label, button], pid=1000, process=process)
    return window, label, button


def _inc_callback(backend, node):
    window = backend.windows[backend.foreground_id]
    label = next(n for n in window.root.children if n.automation_id == "display")
    label.name = str(int(label.name) + 1)


# ---- click --------------------------------------------------------------
def test_click_invoke_pattern_and_diff(wire, fake):
    window, label, button = _text_window(fake, _inc_callback)
    snap = server.snapshot()
    ref = _ref(snap, 'button "加一"')
    label_ref = _ref(snap, 'text "0"')
    result = server.click(ref=ref)
    assert result["ok"] is True
    assert result["action"] == "click"
    assert result["ref"] == ref
    assert result["via"] == "invoke"
    assert result["changed"] is True
    assert result["partial"] is False
    assert result["settle"]["timed_out"] is False
    assert result["settle"]["stable"] is True
    assert result["window"]["ref"] == "w1"
    diff = result["diff"]
    assert diff["counts"] == {"added": 0, "removed": 0, "updated": 1}
    assert diff["updated"][0]["ref"] == label_ref
    assert 'text "0"' in diff["updated"][0]["before"]
    assert 'text "1"' in diff["updated"][0]["after"]
    assert diff["change_ratio"] < 0.5
    assert "snapshot" not in result
    assert label.name == "1"
    assert fake.invoked == [button]
    assert "rect" not in json.dumps(result).casefold()


def test_click_mouse_fallback_and_secondary_clicks(wire, fake):
    plain = N("button", "无模式按钮", rect=(10, 10, 80, 30))
    failing = N("button", "失败按钮", patterns=["invoke"], fail_invoke=True, rect=(100, 10, 80, 30))
    fake.add_window("鼠标回退", [plain, failing])
    snap = server.snapshot()
    plain_ref = _ref(snap, "无模式按钮")
    failing_ref = _ref(snap, "失败按钮")
    res_plain = server.click(ref=plain_ref)
    assert res_plain["ok"] is True
    assert res_plain["via"] == "mouse"
    # plain rect center = (50, 25)
    assert fake.clicks[-1] == (50, 25, "left", 1)
    res_fail = server.click(ref=failing_ref)
    assert res_fail["ok"] is True
    assert res_fail["via"] == "mouse"
    assert fake.clicks[-1] == (140, 25, "left", 1)
    # right click and double click go straight to mouse
    res_right = server.click(ref=failing_ref, button="right")
    assert res_right["via"] == "mouse"
    assert fake.clicks[-1] == (140, 25, "right", 1)
    res_double = server.click(ref=failing_ref, count=2)
    assert res_double["via"] == "mouse"
    assert fake.clicks[-1] == (140, 25, "left", 2)


def test_click_pattern_priorities(wire, fake):
    checkbox = N("checkbox", "同意", patterns=["invoke", "toggle"], toggle_state="off", rect=(10, 10, 20, 20))
    radio = N("radiobutton", "选项A", patterns=["selectionitem", "invoke"], rect=(10, 40, 20, 20))
    tree = N("treeitem", "节点", patterns=["expandcollapse"], expand_state="collapsed", rect=(10, 70, 80, 20))
    menu = N("menuitem", "文件", patterns=["expandcollapse", "invoke"], expand_state="collapsed", rect=(10, 100, 80, 20))
    combo = N("combobox", "颜色", patterns=["expandcollapse", "invoke"], expand_state="collapsed", rect=(10, 130, 100, 20))
    listitem = N("listitem", "项目", patterns=["invoke"], rect=(10, 160, 80, 20))
    fake.add_window("优先级", [checkbox, radio, tree, menu, combo, listitem])
    snap = server.snapshot()
    res = server.click(ref=_ref(snap, 'checkbox "同意"'))
    assert res["via"] == "toggle" and checkbox.toggle_state == "on"
    res = server.click(ref=_ref(snap, 'radiobutton "选项A"'))
    assert res["via"] == "selection" and radio.is_selected is True
    res = server.click(ref=_ref(snap, 'treeitem "节点"'))
    assert res["via"] == "toggle" and tree.expand_state == "expanded"
    res = server.click(ref=_ref(snap, 'menuitem "文件"'))
    assert res["via"] == "invoke"
    res = server.click(ref=_ref(snap, 'combobox "颜色"'))
    assert res["via"] == "toggle" and combo.expand_state == "expanded"
    res = server.click(ref=_ref(snap, 'listitem "项目"'))
    assert res["via"] == "invoke"
    assert fake.invoked == [menu, listitem]
    assert fake.selected == [radio]


def test_click_not_actionable_reasons(wire, fake):
    disabled = N("button", "禁用", patterns=["invoke"], enabled=False, rect=(10, 10, 80, 30))
    hidden = N("button", "稍后隐藏", patterns=["invoke"], rect=(10, 50, 80, 30))
    empty = N("button", "稍后零面积", patterns=["invoke"], rect=(10, 90, 80, 30))
    window = fake.add_window("不可用", [disabled, hidden, empty])
    snap = server.snapshot()
    res_disabled = server.click(ref=_ref(snap, 'button "禁用"'))
    assert res_disabled["error"]["code"] == "not_actionable"
    assert res_disabled["error"]["details"]["reason"] == "disabled"
    hidden.offscreen = True
    res_hidden = server.click(ref=_ref(snap, 'button "稍后隐藏"'))
    assert res_hidden["error"]["code"] == "not_actionable"
    assert res_hidden["error"]["details"]["reason"] == "offscreen"
    empty.rect = Rect(10, 90, 0, 0)
    res_empty = server.click(ref=_ref(snap, 'button "稍后零面积"'))
    assert res_empty["error"]["code"] == "not_actionable"
    assert res_empty["error"]["details"]["reason"] == "offscreen"
    # minimized window
    window.minimized = True
    res_min = server.click(ref=_ref(snap, 'button "禁用"'))
    assert res_min["error"]["code"] in ("not_actionable",)
    assert res_min["error"]["details"]["reason"] == "offscreen"
    assert fake.invoked == [] and fake.clicks == []


def test_click_focus_failure(wire, fake):
    fake.add_window("前台窗口", [N("button", "A", patterns=["invoke"])], pid=1, process="a.exe")
    fake.add_window(
        "目标窗口",
        [N("button", "B", rect=(10, 10, 80, 30))],
        pid=2,
        process="b.exe",
    )
    server.window_list()
    snap = server.snapshot(window="w2")
    ref = _ref(snap, 'button "B"')
    fake.fail_focus = True
    result = server.click(ref=ref)
    assert result["ok"] is False
    assert result["error"]["code"] == "focus_failed"


def test_click_invalid_arguments(wire, fake):
    fake.add_window("窗口", [N("button", "A", patterns=["invoke"])])
    assert server.click(ref="")["error"]["code"] == "invalid_argument"
    assert server.click(ref="e1", button="bogus")["error"]["code"] == "invalid_argument"
    assert server.click(ref="e1", count=3)["error"]["code"] == "invalid_argument"
    assert server.click(ref="e1", count=True)["error"]["code"] == "invalid_argument"


def test_click_pending_invoke_job(wire, fake):
    window, label, button = _text_window(fake, _inc_callback)
    button.defer_invoke_ticks = 3
    snap = server.snapshot()
    ref = _ref(snap, 'button "加一"')
    result = server.click(ref=ref)
    assert result["ok"] is True
    assert result["via"] == "invoke"
    assert result["partial"] is False
    assert result["changed"] is True
    assert label.name == "1"
    assert fake.fake_pending == {}


def test_click_pending_invoke_job_error(wire, fake):
    def boom(_backend, _node):
        raise RuntimeError("模拟异常")

    button = N("button", "出错按钮", patterns=["invoke"], defer_invoke_ticks=2, on_invoke=boom)
    fake.add_window("出错", [button])
    snap = server.snapshot()
    ref = _ref(snap, 'button "出错按钮"')
    result = server.click(ref=ref)
    assert result["ok"] is False
    assert result["error"]["code"] == "action_failed"
    assert fake.fake_pending == {}


def test_settle_timeout_returns_partial(wire_factory, fake):
    window, label, button = _text_window(fake, _inc_callback)
    wire_factory(settle_timeout=0.15, settle_quiet=0.5)
    snap = server.snapshot()
    ref = _ref(snap, 'button "加一"')
    result = server.click(ref=ref)
    assert result["ok"] is True
    assert result["partial"] is True
    assert result["settle"]["timed_out"] is True
    assert result["settle"]["stable"] is False
    assert result["changed"] is True
    assert label.name == "1"


def test_settle_timeout_with_pending_job(wire_factory, fake):
    window, label, button = _text_window(fake, _inc_callback)
    button.defer_invoke_ticks = 100
    wire_factory(settle_timeout=0.15, settle_quiet=0.04)
    snap = server.snapshot()
    ref = _ref(snap, 'button "加一"')
    result = server.click(ref=ref)
    assert result["ok"] is True
    assert result["partial"] is True
    assert result["settle"]["timed_out"] is True
    assert result["via"] == "invoke"
    assert fake.fake_pending == {}


def test_window_switch_returns_full_snapshot(wire, fake):
    def open_new(backend, _node):
        backend.add_window(
            "新窗口",
            [N("button", "新按钮", patterns=["invoke"], rect=(10, 10, 80, 30))],
            pid=2000,
            process="new.exe",
        )
        backend.foreground_id = max(backend.windows.keys())

    window, label, button = _text_window(fake, open_new)
    snap = server.snapshot()
    ref = _ref(snap, 'button "加一"')
    result = server.click(ref=ref)
    assert result["ok"] is True
    assert result["window"]["title"] == "新窗口"
    assert result["diff"]["window_changed"] is True
    assert result["new_windows"] and result["new_windows"][0]["title"] == "新窗口"
    assert "snapshot" in result
    assert '- window "新窗口"' in result["snapshot"]
    assert "新按钮" in result["snapshot"]
    assert result["interactive_count"] >= 1
    # old refs invalid after foreground switch, and error carries the latest snapshot
    stale = server.click(ref=ref)
    assert stale["error"]["code"] == "stale_ref"
    assert "新窗口" in stale["error"]["details"]["snapshot"]


def test_large_change_returns_full_snapshot(wire, fake):
    labels = [N("text", f"条目{i}", rect=(10, 10 + i * 20, 100, 18)) for i in range(4)]

    def replace_all(backend, node):
        window = backend.windows[backend.foreground_id]
        window.root.children = [node] + [
            N("text", f"新条目{i}", rect=(10, 10 + i * 20, 100, 18)) for i in range(4)
        ]
        backend._prepare_window(window)

    button = N("button", "刷新", patterns=["invoke"], rect=(10, 120, 80, 30), on_invoke=replace_all)
    fake.add_window("大变化", labels + [button])
    snap = server.snapshot()
    ref = _ref(snap, 'button "刷新"')
    result = server.click(ref=ref)
    assert result["ok"] is True
    assert result["diff"]["change_ratio"] > 0.5
    assert "snapshot" in result
    assert "新条目0" in result["snapshot"]
    assert "条目0" not in result["snapshot"].replace("新条目0", "")


# ---- fill ---------------------------------------------------------------
def test_fill_valuepattern_and_verification(wire, fake):
    edit = N(
        "edit",
        "姓名输入框",
        automation_id="txtName",
        value="",
        patterns=["value"],
        is_readonly=False,
        rect=(10, 10, 200, 24),
    )
    window = fake.add_window("表单", [edit])
    snap = server.snapshot()
    ref = _ref(snap, "姓名输入框")
    result = server.fill(ref=ref, value="张三")
    assert result["ok"] is True
    assert result["action"] == "fill"
    assert result["via"] == "value"
    assert result["value"] == "张三"
    assert result["value_len"] == 2
    assert result["verified"] is True
    assert result["validation_message"] is None
    assert result["form_error"] is None
    assert "verify_hint" not in result
    assert edit.value == "张三"
    assert result["changed"] is True
    # clearing value
    cleared = server.fill(ref=ref, value="")
    assert cleared["ok"] is True
    assert cleared["verified"] is True
    assert cleared["value"] == "" and cleared["value_len"] == 0
    assert edit.value == ""


def test_fill_verification_mismatch_and_newline_normalization(wire, fake):
    noop = N("edit", "不变", value="", patterns=["value"], value_set_noop=True, rect=(10, 10, 100, 24))
    norm = N("edit", "换行", value="", patterns=["value"], rect=(10, 40, 100, 24))
    norm.on_set_value = lambda b, n, v: setattr(n, "value", "line1\r\nline2") or True
    fake.add_window("校验", [noop, norm])
    snap = server.snapshot()
    res_noop = server.fill(ref=_ref(snap, 'edit "不变"'), value="abc")
    assert res_noop["ok"] is True
    assert res_noop["verified"] is False
    assert res_noop["via"] == "value"
    assert res_noop["verify_hint"]
    assert noop.value == ""
    res_norm = server.fill(ref=_ref(snap, 'edit "换行"'), value="line1\nline2")
    assert res_norm["verified"] is True


def test_fill_keyboard_fallback_and_password_masking(wire, fake):
    raising = N("edit", "外置编辑", value="旧值", patterns=["value"], value_set_raises=True, rect=(10, 10, 120, 24))
    password = N("edit", "密码", value="", patterns=["value"], is_password=True, rect=(10, 40, 120, 24))
    fake.add_window("密码表单", [raising, password])
    snap = server.snapshot()
    res_kb = server.fill(ref=_ref(snap, 'edit "外置编辑"'), value="新值")
    assert res_kb["ok"] is True
    assert res_kb["via"] == "keyboard"
    assert res_kb["verified"] is True
    assert res_kb["value"] == "新值"
    assert raising.value == "新值"
    assert "Ctrl+A" in fake.keys
    assert fake.typed == ["新值"]
    res_pw = server.fill(ref=_ref(snap, 'edit "密码"'), value="p@ssw0rd!")
    assert res_pw["ok"] is True
    assert res_pw["via"] == "value"
    assert res_pw["value"] == "•••"
    assert res_pw["value_len"] == len("p@ssw0rd!")
    assert res_pw["verified"] is True
    assert password.value == "p@ssw0rd!"
    blob = json.dumps(res_pw, ensure_ascii=False)
    assert "p@ssw0rd!" not in blob
    assert "value=" not in blob or "•••" in blob


def test_fill_readonly_and_non_editable(wire, fake):
    readonly = N("edit", "只读", value="固定", patterns=["value"], is_readonly=True, rect=(10, 10, 100, 24))
    button = N("button", "按钮", patterns=["invoke"], rect=(10, 40, 80, 30))
    disabled = N("edit", "禁用编辑", value="", patterns=["value"], enabled=False, rect=(10, 70, 100, 24))
    fake.add_window("不可填", [readonly, button, disabled])
    snap = server.snapshot()
    res_ro = server.fill(ref=_ref(snap, 'edit "只读"'), value="x")
    assert res_ro["error"]["code"] == "not_actionable"
    assert res_ro["error"]["details"]["reason"] == "readonly"
    res_btn = server.fill(ref=_ref(snap, 'button "按钮"'), value="x")
    assert res_btn["error"]["code"] == "unsupported_action"
    res_dis = server.fill(ref=_ref(snap, 'edit "禁用编辑"'), value="x")
    assert res_dis["error"]["code"] == "not_actionable"
    assert res_dis["error"]["details"]["reason"] == "disabled"
    assert server.fill(ref="", value="x")["error"]["code"] == "invalid_argument"
    assert server.fill(ref="e1", value=123)["error"]["code"] == "invalid_argument"


def test_fill_validation_message_and_form_error(wire, fake):
    edit = N(
        "edit",
        "邮箱",
        value="",
        patterns=["value"],
        value_set_noop=True,
        item_status="格式错误",
        rect=(10, 10, 120, 24),
    )
    error_text = N("text", "输入无效，请检查", rect=(10, 40, 150, 20))
    fake.add_window("校验错误", [edit, error_text])
    snap = server.snapshot()
    ref = _ref(snap, 'edit "邮箱"')
    result = server.fill(ref=ref, value="not-an-email")
    assert result["ok"] is True
    assert result["verified"] is False
    assert result["validation_message"] == "格式错误"
    assert result["form_error"] == "输入无效，请检查"
    # verified success suppresses form_error lookup
    edit.value_set_noop = False
    edit.item_status = ""
    ok = server.fill(ref=ref, value="a@b.com")
    assert ok["verified"] is True
    assert ok["validation_message"] is None
    assert ok["form_error"] is None


# ---- type / press -------------------------------------------------------
def test_type_with_ref_foreground_and_submit(wire, fake):
    edit = N(
        "edit",
        "输入框",
        automation_id="input",
        value="",
        patterns=["value"],
        is_readonly=False,
        rect=(10, 10, 200, 24),
    )
    button = N("button", "确定", patterns=["invoke"], rect=(10, 40, 80, 30))
    fake.add_window("打字", [edit, button])
    snap = server.snapshot()
    ref = _ref(snap, "输入框")
    res = server.type_text(ref=ref, text="hello")
    assert res["ok"] is True
    assert res["action"] == "type"
    assert res["ref"] == ref
    assert res["via"] == "keyboard"
    assert res["text_len"] == 5
    assert res["submitted"] is False
    assert "text" not in res
    assert edit.value == "hello"
    assert fake.typed == ["hello"]
    assert fake.focused[-1] is edit
    res2 = server.type_text(text="X", submit=True)
    assert res2["ok"] is True
    assert res2["ref"] is None
    assert res2["submitted"] is True
    assert res2["text_len"] == 1
    assert edit.value == "helloX"
    assert fake.enter_count == 1
    res3 = server.press(keys="Enter")
    assert res3["ok"] is True
    assert fake.enter_count == 2
    res_submit_only = server.type_text(ref=ref, text="", submit=True)
    assert res_submit_only["ok"] is True
    assert res_submit_only["submitted"] is True
    assert fake.enter_count == 3
    assert server.type_text(text="", submit=False)["error"]["code"] == "invalid_argument"
    assert server.type_text(text="x" * 10001)["error"]["code"] == "invalid_argument"


def test_type_into_non_foreground_window_focuses(wire, fake):
    fake.add_window("前台", [N("button", "A", patterns=["invoke"])], pid=1, process="a.exe")
    edit = N("edit", "目标编辑", value="", patterns=["value"], rect=(10, 10, 100, 24))
    fake.add_window("后台", [edit], pid=2, process="b.exe")
    server.window_list()
    snap = server.snapshot(window="w2")
    ref = _ref(snap, "目标编辑")
    result = server.type_text(ref=ref, text="abc")
    assert result["ok"] is True
    assert fake.windows[fake.foreground_id].title == "后台"
    assert edit.value == "abc"


def test_press_keys_and_validation(wire, fake):
    edit = N("edit", "输入", value="", patterns=["value"], rect=(10, 10, 100, 24))
    fake.add_window("按键", [edit])
    snap = server.snapshot()
    ref = _ref(snap, 'edit "输入"')
    res = server.press(keys="Ctrl+S")
    assert res["ok"] is True
    assert res["via"] == "keyboard"
    assert res["keys"] == "Ctrl+S"
    assert res["action"] == "press"
    assert fake.keys[-1] == "Ctrl+S"
    res2 = server.press(keys="Enter", ref=ref)
    assert res2["ok"] is True
    assert fake.keys[-1] == "Enter"
    assert fake.focused[-1] is edit
    for bad in ("", "Ctrl+", "BogusKey", "Ctrl+A+B", "Ctrl+Ctrl+A"):
        result = server.press(keys=bad)
        assert result["error"]["code"] == "invalid_argument", bad
    assert len(fake.keys) == 2


# ---- toggle / select / scroll / hover -----------------------------------
def test_toggle_action(wire, fake):
    checkbox = N("checkbox", "同意", patterns=["toggle"], toggle_state="off", rect=(10, 10, 20, 20))
    button = N("button", "普通按钮", patterns=["invoke"], rect=(10, 40, 80, 30))
    fake.add_window("开关", [checkbox, button])
    snap = server.snapshot()
    ref = _ref(snap, 'checkbox "同意"')
    res = server.toggle(ref=ref)
    assert res["ok"] is True
    assert res["via"] == "toggle"
    assert res["checked"] == "on" and res["state"] == "on"
    assert res["changed"] is True
    assert checkbox.toggle_state == "on"
    res2 = server.toggle(ref=ref)
    assert res2["checked"] == "off"
    res_btn = server.toggle(ref=_ref(snap, 'button "普通按钮"'))
    assert res_btn["error"]["code"] == "unsupported_action"


def test_select_via_value_pattern(wire, fake):
    options = ["Red", "Green", "Blue"]

    def set_color(_b, node, value):
        if value in options:
            node.value = value
            return True
        return False

    combo = N(
        "combobox",
        "Color",
        value="Red",
        patterns=["value"],
        is_readonly=False,
        on_set_value=set_color,
        rect=(10, 10, 160, 24),
    )
    fake.add_window("颜色", [combo])
    snap = server.snapshot()
    ref = _ref(snap, 'combobox "Color"')
    result = server.select(ref=ref, option="Green")
    assert result["ok"] is True
    assert result["via"] == "value"
    assert result["option"] == "Green"
    assert combo.value == "Green"
    assert result["changed"] is True


def test_select_via_selection_item_and_expand_fallback(wire, fake):
    item = N("listitem", "项目B", patterns=["selectionitem"], is_selected=False, rect=(10, 10, 100, 20))
    combo_items = [
        N("listitem", "红色", patterns=["selectionitem"], rect=(10, 60, 100, 20)),
        N("listitem", "蓝色", patterns=["selectionitem"], rect=(10, 80, 100, 20)),
    ]
    combo = N(
        "combobox",
        "颜色下拉",
        patterns=["expandcollapse"],
        expand_state="collapsed",
        children=combo_items,
        rect=(10, 40, 120, 24),
    )
    fake.add_window("列表", [item, combo])
    snap = server.snapshot()
    res_item = server.select(ref=_ref(snap, 'listitem "项目B"'), option="项目B")
    assert res_item["ok"] is True
    assert res_item["via"] == "selection"
    assert item.is_selected is True
    combo_ref = _ref(snap, 'combobox "颜色下拉"')
    res_combo = server.select(ref=combo_ref, option="蓝色")
    assert res_combo["ok"] is True
    assert res_combo["via"] == "selection"
    assert combo_items[1].is_selected is True
    assert combo.expand_state == "collapsed"
    missing = server.select(ref=combo_ref, option="紫色")
    assert missing["ok"] is False
    assert missing["error"]["code"] == "action_failed"
    assert server.select(ref=combo_ref, option="")["error"]["code"] == "invalid_argument"


def test_select_keyboard_cycle_fallback(wire, fake):
    options = ["Red", "Green", "Blue"]
    state = {"i": 0}

    def arrow(_b, key, focused):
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
        rect=(10, 10, 100, 24),
    )
    fake.add_window("键盘选择", [combo])
    fake.on_arrow = arrow
    snap = server.snapshot()
    ref = _ref(snap, 'combobox "只读颜色"')
    result = server.select(ref=ref, option="Blue")
    assert result["ok"] is True
    assert result["via"] == "keyboard"
    assert combo.value == "Blue"
    assert fake.keys.count("Down") == 2


def test_scroll_pattern_wheel_and_validation(wire, fake):
    scroller = N("pane", "可滚动区", patterns=["scroll"], rect=(10, 20, 300, 200))
    plain = N("custom", "普通区", patterns=[], rect=(10, 240, 300, 100))
    window = fake.add_window("滚动", [scroller, plain])
    snap = server.snapshot()
    res_pat = server.scroll(ref=_ref(snap, 'pane "可滚动区"'), direction="down", amount=600)
    assert res_pat["ok"] is True
    assert res_pat["via"] == "pattern"
    assert fake.scrolled == [(scroller, "down", 600)]
    res_wheel = server.scroll(ref=_ref(snap, 'custom "普通区"'), direction="up", amount=300)
    assert res_wheel["ok"] is True
    assert res_wheel["via"] == "wheel"
    assert fake.wheels[-1] == (160, 290, "up", 300)
    res_none = server.scroll(direction="down", amount=600)
    assert res_none["ok"] is True
    assert res_none["via"] == "wheel"
    assert fake.wheels[-1] == (400, 300, "down", 600)
    assert server.scroll(direction="bogus")["error"]["code"] == "invalid_argument"
    assert server.scroll(amount=0)["error"]["code"] == "invalid_argument"
    assert server.scroll(amount=True)["error"]["code"] == "invalid_argument"
    assert window.minimized is False


def test_hover_action(wire, fake):
    button = N("button", "按钮", enabled=False, patterns=[], rect=(10, 10, 80, 30))
    hidden = N("button", "隐藏", rect=(10, 50, 80, 30))
    fake.add_window("悬停", [button, hidden])
    snap = server.snapshot()
    hidden.offscreen = True
    res = server.hover(ref=_ref(snap, 'button "按钮"'))
    assert res["ok"] is True
    assert res["action"] == "hover"
    assert res["via"] == "mouse"
    assert fake.moves == [(50, 25)]
    res_hidden = server.hover(ref=_ref(snap, 'button "隐藏"'))
    assert res_hidden["error"]["code"] == "not_actionable"
    assert res_hidden["error"]["details"]["reason"] == "offscreen"


# ---- form_state ---------------------------------------------------------
def test_form_state_fields_and_masking(wire, fake):
    name_edit = N("edit", "姓名", value="张三", patterns=["value"], rect=(10, 10, 120, 24))
    password = N("edit", "密码", value="pw12345", patterns=["value"], is_password=True, rect=(10, 40, 120, 24))
    checkbox = N("checkbox", "同意", patterns=["toggle"], toggle_state="on", is_required=True, rect=(10, 70, 20, 20))
    readonly = N("edit", "只读", value="固定", patterns=["value"], is_readonly=True, item_status="不可修改", rect=(10, 100, 120, 24))
    plain_text = N("text", "普通文本", rect=(10, 130, 100, 20))
    hidden = N("edit", "隐藏字段", value="", patterns=["value"], offscreen=True)
    doc_no_value = N("document", "无值文档", patterns=["text"], rect=(10, 160, 100, 20))
    doc_with_value = N("document", "正文", value="abc", patterns=["value"], rect=(10, 190, 100, 20))
    fake.add_window("表单状态", [name_edit, password, checkbox, readonly, plain_text, hidden, doc_no_value, doc_with_value])
    payload = server.form_state()
    assert payload["ok"] is True
    assert payload["window"]["ref"] == "w1"
    fields = payload["fields"]
    by_name = {f["name"]: f for f in fields}
    assert set(by_name) == {"姓名", "密码", "同意", "只读", "正文"}
    assert payload["count"] == 5
    assert by_name["姓名"]["type"] == "text"
    assert by_name["姓名"]["value"] == "张三"
    assert by_name["姓名"]["required"] is False
    assert by_name["姓名"]["valid"] is True
    assert by_name["密码"]["type"] == "password"
    assert by_name["密码"]["value"] == "•••"
    assert by_name["同意"]["type"] == "checkbox"
    assert by_name["同意"]["checked"] == "on"
    assert by_name["同意"]["required"] is True
    assert by_name["只读"]["error"] == "不可修改"
    assert by_name["正文"]["value"] == "abc"
    blob = json.dumps(payload, ensure_ascii=False)
    assert "pw12345" not in blob
    assert "rect" not in blob.casefold()
    for field in fields:
        assert field["ref"].startswith("e")
    # fields refs are actionable tokens
    assert server.element_info(ref=by_name["姓名"]["ref"])["ok"] is True


def test_form_state_empty_scenarios(wire, fake):
    assert server.form_state()["diagnostics"]["reason"] == "no_window"
    fake.add_window("空", [])
    res = server.form_state()
    assert res["ok"] is True and res["fields"] == []
    assert res["diagnostics"]["reason"] == "no_uia_nodes"
    fake.windows.clear()
    fake.foreground_id = None
    fake.add_window("最小化", [N("edit", "姓名", patterns=["value"])], minimized=True)
    listing = server.window_list(include_minimized=True)
    res2 = server.form_state(window=listing["windows"][-1]["ref"])
    assert res2["diagnostics"]["reason"] == "window_minimized"


# ---- wait_for -----------------------------------------------------------
def test_wait_for_window_and_text(wire, fake):
    ok_title = server.wait_for(window_title_contains="等待", timeout=0.2, poll=0.05)
    assert ok_title["ok"] is True and ok_title["matched"] is False
    assert ok_title["partial"] is True and ok_title["timed_out"] is True
    label = N("text", "加载中", rect=(10, 10, 100, 20))
    fake.add_window("等待目标", [label])
    res = server.wait_for(window_title_contains="等待", timeout=0.3, poll=0.05)
    assert res["ok"] is True and res["matched"] is True and res["partial"] is False
    assert res["last_state"]["window_title_contains"] is True
    res_text = server.wait_for(text="加载中", timeout=0.3, poll=0.05)
    assert res_text["ok"] is True and res_text["matched"] is True
    assert res_text["last_state"]["text"] is True
    # mutate text asynchronously
    def mutate():
        time.sleep(0.12)
        label.name = "已完成"

    threading.Thread(target=mutate, daemon=True).start()
    res_change = server.wait_for(text="已完成", timeout=1.0, poll=0.05)
    assert res_change["ok"] is True and res_change["matched"] is True
    assert res_change["elapsed_ms"] >= 50
    res_missing = server.wait_for(text="不存在", timeout=0.15, poll=0.05)
    assert res_missing["ok"] is True
    assert res_missing["matched"] is False and res_missing["partial"] is True
    assert res_missing["last_state"]["text"] is False
    assert res_missing["hint"]


def test_wait_for_ref_states(wire, fake):
    edit = N("edit", "字段", value="old", patterns=["value"], rect=(10, 10, 100, 24))
    fake.add_window("等待引用", [edit])
    snap = server.snapshot()
    ref = _ref(snap, 'edit "字段"')
    res_visible = server.wait_for(ref=ref, state="visible", timeout=0.2, poll=0.05)
    assert res_visible["matched"] is True
    assert res_visible["last_state"]["ref"]["visible"] is True
    res_enabled = server.wait_for(ref=ref, state="enabled", timeout=0.2, poll=0.05)
    assert res_enabled["matched"] is True
    res_value = server.wait_for(ref=ref, state="value", value="old", timeout=0.2, poll=0.05)
    assert res_value["matched"] is True
    res_value_bad = server.wait_for(ref=ref, state="value", value="new", timeout=0.15, poll=0.05)
    assert res_value_bad["matched"] is False and res_value_bad["partial"] is True
    # async value mutation
    def set_value():
        time.sleep(0.1)
        edit.value = "new"

    threading.Thread(target=set_value, daemon=True).start()
    res_value_wait = server.wait_for(ref=ref, state="value", value="new", timeout=1.0, poll=0.05)
    assert res_value_wait["matched"] is True
    # disabled -> enabled wait
    edit.enabled = False
    res_disabled = server.wait_for(ref=ref, state="enabled", timeout=0.15, poll=0.05)
    assert res_disabled["matched"] is False and res_disabled["partial"] is True
    assert res_disabled["last_state"]["ref"]["enabled"] is False
    # gone
    fake.remove_node(edit)
    res_gone = server.wait_for(ref=ref, state="gone", timeout=0.3, poll=0.05)
    assert res_gone["matched"] is True
    # stale ref in non-gone state is an error with latest snapshot
    res_stale = server.wait_for(ref=ref, state="visible", timeout=0.2, poll=0.05)
    assert res_stale["ok"] is False
    assert res_stale["error"]["code"] == "stale_ref"
    assert "snapshot" in res_stale["error"]["details"]


def test_wait_for_validation(wire, fake):
    assert server.wait_for()["error"]["code"] == "invalid_argument"
    assert server.wait_for(state="bogus", text="x")["error"]["code"] == "invalid_argument"
    assert server.wait_for(state="value", ref="e1")["error"]["code"] == "invalid_argument"
    assert server.wait_for(value="x")["error"]["code"] == "invalid_argument"
    assert server.wait_for(text="x", timeout=0)["error"]["code"] == "invalid_argument"
    assert server.wait_for(text="x", poll=0)["error"]["code"] == "invalid_argument"


# ---- dialog -------------------------------------------------------------
def _dialog_app(fake, *, extra_children=None, buttons=("是(Y)", "否(N)")):
    status = N("text", "状态: 就绪", automation_id="lblStatus", rect=(10, 80, 200, 20))
    other = N("button", "其他按钮", automation_id="btnOther", patterns=["invoke"], rect=(10, 110, 80, 30))

    def open_dialog(backend, _node):
        window = backend.windows[backend.foreground_id]
        backend.open_dialog(
            window,
            title="确认操作",
            message="确定要继续吗？",
            buttons=buttons,
            extra_children=extra_children,
            on_close=lambda b, label: setattr(status, "name", f"对话框结果: {label}"),
        )

    opener = N("button", "打开对话框", automation_id="btnDialog", patterns=["invoke"], rect=(10, 10, 100, 30), on_invoke=open_dialog)
    window = fake.add_window("确认应用", [opener, status, other], pid=3000, process="dialog.exe")
    return window, opener, status, other


def test_dialog_open_error_and_manual_dismiss(wire, fake):
    window, opener, status, other = _dialog_app(fake)
    snap = server.snapshot()
    opener_ref = _ref(snap, 'button "打开对话框"')
    result = server.click(ref=opener_ref)
    assert result["ok"] is False
    assert result["error"]["code"] == "dialog_open"
    dialog = result["error"]["details"]["dialog"]
    assert dialog["type"] == "message_box"
    assert dialog["title"] == "确认操作"
    assert dialog["message"] == "确定要继续吗？"
    assert dialog["window_ref"].startswith("w")
    assert [b["name"] for b in dialog["buttons"]] == ["是(Y)", "否(N)"]
    assert all(b["ref"].startswith("e") for b in dialog["buttons"])
    assert "确定要继续吗？" in dialog["snapshot"]
    assert "是(Y)" in dialog["snapshot"]
    assert "rect" not in json.dumps(result).casefold()
    # pending dialog blocks other actions with dialog_open
    blocked = server.click(ref=_ref(snap, 'button "其他按钮"'))
    assert blocked["error"]["code"] == "dialog_open"
    assert blocked["error"]["details"]["dialog"]["title"] == "确认操作"
    info = server.desktop_info()
    assert info["pending_dialog"] is True
    listing = server.window_list()
    dialog_win = next(w for w in listing["windows"] if w["title"] == "确认操作")
    assert dialog_win.get("dialog") is True
    # snapshot while dialog is foreground shows the dialog window
    snap_dialog = server.snapshot()
    assert snap_dialog["window"]["title"] == "确认操作"
    assert "确定要继续吗？" in snap_dialog["snapshot"]
    # dismiss via dialog()
    dismissed = server.dialog(action="dismiss")
    assert dismissed["ok"] is True
    assert dismissed["action"] == "dialog"
    assert dismissed["dialog_action"]["action"] == "dismiss"
    assert dismissed["dialog_action"]["button"] == "否(N)"
    assert dismissed["dialog_action"]["via"] == "invoke"
    assert dismissed["dialog_action"]["dialog_closed"] is True
    assert dismissed["dialog"]["message"] == "确定要继续吗？"
    assert dismissed["window"]["title"] == "确认应用"
    assert "snapshot" in dismissed  # switched from dialog back to owner window
    assert "对话框结果: 否(N)" in dismissed["snapshot"]
    assert status.name == "对话框结果: 否(N)"
    assert server.session_list()["sessions"][0]["pending_dialog"] is False
    # no dialog open now
    not_open = server.dialog(action="accept")
    assert not_open["ok"] is False
    assert not_open["error"]["code"] == "dialog_not_open"


def test_dialog_explicit_button_ref_and_validation(wire, fake):
    window, opener, status, other = _dialog_app(fake)
    snap = server.snapshot()
    opener_ref = _ref(snap, 'button "打开对话框"')
    other_ref = _ref(snap, 'button "其他按钮"')
    opened = server.click(ref=opener_ref)
    assert opened["error"]["code"] == "dialog_open"
    buttons = opened["error"]["details"]["dialog"]["buttons"]
    yes_ref = next(b["ref"] for b in buttons if b["name"] == "是(Y)")
    # old parent refs are stale after foreground switched to the dialog
    stale_parent = server.dialog(action="dismiss", button_ref=other_ref)
    assert stale_parent["error"]["code"] == "stale_ref"
    # a fresh parent-window ref still does not belong to the dialog window
    parent_snap = server.snapshot(window="w1")
    parent_ref = _ref(parent_snap, 'button "其他按钮"')
    bad = server.dialog(action="dismiss", button_ref=parent_ref)
    assert bad["ok"] is False
    assert bad["error"]["code"] == "invalid_argument"
    # explicit button_ref overrides heuristic choice
    done = server.dialog(action="dismiss", button_ref=yes_ref)
    assert done["ok"] is True
    assert done["dialog_action"]["button"] == "是(Y)"
    assert done["dialog_action"]["button_ref"] == yes_ref
    assert status.name == "对话框结果: 是(Y)"
    assert server.dialog(action="bogus")["error"]["code"] == "invalid_argument"


def test_dialog_auto_accept_and_dismiss(wire, fake):
    window, opener, status, other = _dialog_app(fake)
    server.session_open(session="auto_ok", auto_dialog="accept")
    snap = server.snapshot(session="auto_ok")
    ref = _ref(snap, 'button "打开对话框"')
    result = server.click(session="auto_ok", ref=ref)
    assert result["ok"] is True, result
    assert result["action"] == "click"
    assert result["dialog_action"]["action"] == "accept"
    assert result["dialog_action"]["button"] == "是(Y)"
    assert result["dialog"]["type"] == "message_box"
    assert result["dialog"]["message"] == "确定要继续吗？"
    assert result["window"]["title"] == "确认应用"
    assert status.name == "对话框结果: 是(Y)"
    assert "snapshot" in result
    assert "对话框结果: 是(Y)" in result["snapshot"]
    info = server.session_list()
    auto = next(s for s in info["sessions"] if s["name"] == "auto_ok")
    assert auto["pending_dialog"] is False
    # result tokens are usable afterward
    new_snap = server.snapshot(session="auto_ok")
    assert new_snap["ok"] is True
    # dismiss variant
    server.session_open(session="auto_no", auto_dialog="dismiss")
    snap2 = server.snapshot(session="auto_no")
    ref2 = _ref(snap2, 'button "打开对话框"')
    result2 = server.click(session="auto_no", ref=ref2)
    assert result2["ok"] is True
    assert result2["dialog_action"]["action"] == "dismiss"
    assert result2["dialog_action"]["button"] == "否(N)"
    assert status.name == "对话框结果: 否(N)"


def test_dialog_with_text_input(wire, fake):
    field = N("edit", "输入内容", value="", patterns=["value"], rect=(20, 50, 200, 24))
    window, opener, status, other = _dialog_app(fake, extra_children=[field])
    snap = server.snapshot()
    ref = _ref(snap, 'button "打开对话框"')
    opened = server.click(ref=ref)
    assert opened["error"]["code"] == "dialog_open"
    dialog_info = opened["error"]["details"]["dialog"]
    assert dialog_info["type"] == "dialog"  # contains an edit field, not a plain message box
    done = server.dialog(action="accept", text="你好")
    assert done["ok"] is True
    assert done["dialog_action"]["text_len"] == 2
    assert field.value == "你好"
    assert status.name == "对话框结果: 是(Y)"


def test_dialog_text_without_field_fails(wire, fake):
    window, opener, status, other = _dialog_app(fake)
    snap = server.snapshot()
    ref = _ref(snap, 'button "打开对话框"')
    assert server.click(ref=ref)["error"]["code"] == "dialog_open"
    result = server.dialog(action="accept", text="你好")
    assert result["ok"] is False
    assert result["error"]["code"] == "action_failed"
    # dialog is still pending and can be dismissed without text
    done = server.dialog(action="dismiss")
    assert done["ok"] is True


def test_pending_dialog_cleared_when_dialog_closed_externally(wire, fake):
    window, opener, status, other = _dialog_app(fake)
    snap = server.snapshot()
    ref = _ref(snap, 'button "打开对话框"')
    assert server.click(ref=ref)["error"]["code"] == "dialog_open"
    # dialog closes on its own (e.g., user clicked it); the next action should proceed
    dialog_win = next(w for w in fake.windows.values() if w.is_dialog)
    fake.close_dialog(dialog_win)
    fresh_snap = server.snapshot()
    other_ref = _ref(fresh_snap, 'button "其他按钮"')
    result = server.click(ref=other_ref)
    assert result["ok"] is True, result
    assert result["via"] == "invoke"
    assert server.session_list()["sessions"][0]["pending_dialog"] is False


def test_dialog_lost_when_pending_window_disappears(wire, fake):
    window, opener, status, other = _dialog_app(fake)
    snap = server.snapshot()
    ref = _ref(snap, 'button "打开对话框"')
    assert server.click(ref=ref)["error"]["code"] == "dialog_open"
    # simulate the dialog being closed externally
    dialog_win = next(w for w in fake.windows.values() if w.is_dialog)
    fake.windows.pop(dialog_win.window_id)
    fake.foreground_id = window.window_id
    result = server.dialog(action="dismiss")
    assert result["ok"] is False
    assert result["error"]["code"] == "dialog_lost"
    # pending state cleared -> next call is dialog_not_open
    assert server.dialog(action="dismiss")["error"]["code"] == "dialog_not_open"


# ---- app_launch ---------------------------------------------------------
def test_app_launch_validation_not_found_and_policy(wire, fake):
    fake.add_window("窗口", [N("button", "A", patterns=["invoke"])])
    assert server.app_launch(target="")["error"]["code"] == "invalid_argument"
    assert server.app_launch(target="x", args="bad")["error"]["code"] == "invalid_argument"
    assert server.app_launch(target="x", args=["ok", 3])["error"]["code"] == "invalid_argument"
    assert server.app_launch(target="x", wait_timeout=0)["error"]["code"] == "invalid_argument"
    assert server.app_launch(target="definitely-not-a-real-app-xyz.exe")["error"]["code"] == "app_not_found"
    assert server.app_launch(target="file:///C:/Windows/win.ini")["error"]["code"] == "policy_blocked"
    assert server.app_launch(target="FILE:///C:/Windows/win.ini")["error"]["code"] == "policy_blocked"
    assert server.app_launch(target="ftp://example.com/a")["error"]["code"] == "policy_blocked"
    exe_name = __import__("os").path.basename(sys.executable)
    server.session_open(session="deny_launch", deny_apps=[exe_name])
    denied = server.app_launch(session="deny_launch", target=sys.executable)
    assert denied["ok"] is False
    assert denied["error"]["code"] == "policy_blocked"
    server.session_open(session="allow_launch", allow_apps=["something-else.exe"])
    denied2 = server.app_launch(session="allow_launch", target=sys.executable)
    assert denied2["error"]["code"] == "policy_blocked"


def test_app_launch_partial_on_timeout(wire, fake):
    _text_window(fake)
    result = server.app_launch(
        target=sys.executable,
        args=["-c", "import time; time.sleep(0.4)"],
        wait_timeout=0.2,
    )
    assert result["ok"] is True
    assert result["action"] == "app_launch"
    assert result["partial"] is True
    assert result["timed_out"] is True
    assert result["window"] is None
    assert result["launched_pid"]


def test_app_launch_success_with_new_window(wire, fake, monkeypatch):
    fake.add_window("当前窗口", [N("button", "A", patterns=["invoke"])])

    class DummyProc:
        pid = 4242

    launched: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        launched.append(list(cmd))
        threading.Timer(
            0.1,
            lambda: fake.add_window(
                "新启动窗口",
                [N("button", "启动按钮", patterns=["invoke"])],
                pid=4242,
                process="notepad.exe",
            ),
        ).start()
        return DummyProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    result = server.app_launch(target="notepad.exe", args=["C:\\tmp\\a.txt"], wait_timeout=2.0)
    assert result["ok"] is True, result
    assert result["partial"] is False
    assert result["timed_out"] is False
    assert result["launched_pid"] == 4242
    assert result["window"]["title"] == "新启动窗口"
    assert result["window"]["ref"].startswith("w")
    assert launched and launched[0][0].lower().endswith("notepad.exe")
    assert launched[0][1:] == ["C:\\tmp\\a.txt"]
    snap = server.snapshot(window=result["window"]["ref"])
    assert snap["ok"] is True
    assert "启动按钮" in snap["snapshot"]


# ---- misc action errors -------------------------------------------------
def test_action_on_elevated_window_is_blocked(wire, fake):
    window, label, button = _text_window(fake, _inc_callback)
    snap = server.snapshot()
    ref = _ref(snap, 'button "加一"')
    window.elevated = True
    result = server.click(ref=ref)
    assert result["ok"] is False
    assert result["error"]["code"] == "elevation_required"
