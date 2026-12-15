from __future__ import annotations

import json

from desksnap import server
from desksnap.backends.base import TreeSnapshot

from fake_backend import FakeNode


def _complex_window(fake):
    edit = FakeNode(
        "edit",
        "文本编辑器",
        automation_id="editor",
        value="hello",
        patterns=["value"],
        has_focus=True,
        rect=(10, 40, 300, 200),
        is_readonly=False,
    )
    save = FakeNode("button", "保存", patterns=["invoke"], rect=(10, 250, 80, 30))
    cancel = FakeNode(
        "button", "取消", patterns=["invoke"], enabled=False, rect=(100, 250, 80, 30)
    )
    password = FakeNode(
        "edit",
        "密码",
        patterns=["value"],
        value="s3cr3t-value",
        is_password=True,
        is_readonly=False,
        rect=(10, 290, 200, 30),
    )
    pw_no_name = FakeNode(
        "edit",
        "",
        patterns=["value"],
        value="topsecret-value",
        is_password=True,
        is_readonly=False,
        rect=(220, 290, 200, 30),
    )
    checkbox = FakeNode(
        "checkbox", "同意", patterns=["toggle", "invoke"], toggle_state="on"
    )
    radio = FakeNode(
        "radiobutton", "选项A", patterns=["selectionitem"], is_selected=True
    )
    treeitem = FakeNode(
        "treeitem",
        "节点",
        patterns=["expandcollapse", "selectionitem"],
        expand_state="expanded",
    )
    offscreen = FakeNode("button", "隐藏按钮", patterns=["invoke"], offscreen=True)
    zero_rect = FakeNode("button", "零面积", patterns=["invoke"], rect=(0, 0, 0, 0))
    unnamed_group = FakeNode(
        "group", "", children=[FakeNode("text", "组内文本", rect=(20, 330, 100, 20))]
    )
    named_group = FakeNode(
        "group",
        "设置",
        rect=(20, 350, 200, 60),
        children=[FakeNode("button", "应用", patterns=["invoke"])],
    )
    menu = FakeNode(
        "menubar",
        "",
        children=[
            FakeNode("menuitem", "文件", patterns=["invoke"]),
            FakeNode("menuitem", "编辑", patterns=["invoke"]),
        ],
    )
    help_btn = FakeNode("button", "", help_text="帮助按钮", patterns=["invoke"])
    aid_btn = FakeNode("button", "", automation_id="autoBtn", patterns=["invoke"])
    value_text = FakeNode("text", "", value="显示值")
    unnamed_image = FakeNode("image", "", patterns=[])
    named_image = FakeNode("image", "图标", patterns=[])
    children = [
        menu,
        edit,
        password,
        pw_no_name,
        checkbox,
        radio,
        treeitem,
        save,
        cancel,
        offscreen,
        zero_rect,
        unnamed_group,
        named_group,
        help_btn,
        aid_btn,
        value_text,
        unnamed_image,
        named_image,
    ]
    return fake.add_window("记事本", children, pid=1000, process="notepad.exe")


def test_snapshot_renders_semantic_text_without_coords(wire, fake):
    _complex_window(fake)
    payload = server.snapshot()
    assert payload["ok"] is True
    assert payload["mode"] == "uia"
    assert payload["requested_mode"] == "auto"
    assert payload["window"] == {
        "ref": "w1",
        "title": "记事本",
        "app": "notepad.exe",
        "pid": 1000,
        "focused": True,
        "minimized": False,
    }
    text = payload["snapshot"]
    assert '- window "记事本" [w1] app="notepad.exe" pid=1000 focused' in text
    assert "  - menubar [e1]:" in text
    assert '    - menuitem "文件" [e2]' in text
    assert '    - menuitem "编辑" [e3]' in text
    assert 'value="hello"' in text and "focused" in text
    assert 'value="•••" type="password"' in text
    assert "disabled" in text
    assert "checked" in text
    assert "selected" in text
    assert "expanded" in text
    assert 'button "帮助按钮"' in text
    assert 'button "autoBtn"' in text
    assert 'text "显示值"' in text
    assert 'group "设置"' in text and 'button "应用"' in text
    assert '  - text "组内文本"' in text  # unnamed group folded, child lifted to level 1
    assert "- group " not in "\n" + text.replace('group "设置"', "")
    assert "图标" in text
    assert "隐藏按钮" not in text
    assert "零面积" not in text
    # password & secrets never leak
    blob = json.dumps(payload, ensure_ascii=False)
    assert "s3cr3t-value" not in blob
    assert "topsecret-value" not in blob
    # no coordinates / rect in snapshot payload
    assert "rect" not in blob.casefold()
    assert "(10," not in text and "(20," not in text
    assert payload["interactive_count"] > 0
    assert payload["interactive_count"] == payload["stats"]["interactive_count"]
    assert payload["stats"]["truncated"] is False
    assert payload["stats"]["rendered_elements"] == payload["stats"]["rendered_nodes"] - 1
    assert payload["stats"]["raw_nodes"] == 22
    assert payload["stats"]["visible_nodes"] == 20
    assert "diagnostics" not in payload


def test_snapshot_refs_are_stable_and_monotonic(wire, fake):
    window = _complex_window(fake)
    first = server.snapshot()
    second = server.snapshot()
    assert first["snapshot"] == second["snapshot"]
    # remove save button, add a new button; old refs kept, new node gets new ref
    save = next(
        n for n in fake._iter_nodes(window) if n.name == "保存"
    )
    save_ref = next(
        line.split("[")[1].split("]")[0]
        for line in first["snapshot"].splitlines()
        if 'button "保存"' in line
    )
    fake.remove_node(save)
    new_btn = FakeNode("button", "新按钮", patterns=["invoke"])
    window.root.children.append(new_btn)
    fake._prepare_window(window)
    third = server.snapshot()
    assert "保存" not in third["snapshot"]
    assert 'button "新按钮"' in third["snapshot"]
    new_ref = next(
        line.split("[")[1].split("]")[0]
        for line in third["snapshot"].splitlines()
        if 'button "新按钮"' in line
    )
    assert new_ref != save_ref
    assert int(new_ref[1:]) > int(save_ref[1:])
    # unchanged node keeps its ref
    old_apply_ref = next(
        line.split("[")[1].split("]")[0]
        for line in first["snapshot"].splitlines()
        if 'button "应用"' in line
    )
    new_apply_ref = next(
        line.split("[")[1].split("]")[0]
        for line in third["snapshot"].splitlines()
        if 'button "应用"' in line
    )
    assert old_apply_ref == new_apply_ref


def test_snapshot_budget_nodes(wire, fake):
    _complex_window(fake)
    payload = server.snapshot(max_nodes=4)
    assert payload["ok"] is True
    assert payload["stats"]["truncated"] is True
    assert payload["stats"]["truncation_reason"] == "budget"
    assert payload["stats"]["rendered_nodes"] == 4
    lines = payload["snapshot"].splitlines()
    assert len(lines) == 4
    assert lines[0].startswith('- window "记事本" [w1]')


def test_snapshot_budget_render_budget(wire, fake):
    _complex_window(fake)
    payload = server.snapshot(max_chars=32)
    assert payload["ok"] is True
    assert payload["snapshot"] == ""
    assert payload["interactive_count"] == 0
    assert payload["diagnostics"]["empty"] is True
    assert payload["diagnostics"]["reason"] == "render_budget"
    assert payload["diagnostics"]["hint"]
    assert payload["stats"]["truncated"] is True


def test_snapshot_prefer_interactive_sorts_first(wire, fake):
    fake.add_window(
        "顺序测试",
        [
            FakeNode("text", "说明文本"),
            FakeNode("button", "行动按钮", patterns=["invoke"]),
        ],
    )
    normal = server.snapshot()
    preferred = server.snapshot(prefer="interactive")
    normal_lines = [line.strip() for line in normal["snapshot"].splitlines()[1:]]
    preferred_lines = [line.strip() for line in preferred["snapshot"].splitlines()[1:]]
    assert normal_lines[0].startswith("- text")
    assert preferred_lines[0].startswith("- button")
    assert set(normal_lines) == set(preferred_lines)


def test_snapshot_diagnostics_scenarios(wire_factory, fake):
    # no_window
    wire_factory()
    payload = server.snapshot()
    assert payload["ok"] is True
    assert payload["window"] is None
    assert payload["snapshot"] == ""
    assert payload["diagnostics"]["reason"] == "no_window"
    assert payload["diagnostics"]["empty"] is True
    server.session_close()

    # no_uia_nodes
    fake.windows.clear()
    fake.foreground_id = None
    fake.add_window("空窗口", [])
    payload = server.snapshot()
    assert payload["diagnostics"]["reason"] == "no_uia_nodes"
    assert payload["snapshot"] == ""
    server.session_close()

    # all_offscreen
    fake.windows.clear()
    fake.foreground_id = None
    fake.add_window(
        "全部隐藏",
        [FakeNode("button", "看不见", patterns=["invoke"], offscreen=True)],
    )
    payload = server.snapshot()
    assert payload["diagnostics"]["reason"] == "all_offscreen"
    server.session_close()

    # no_meaningful_nodes
    fake.windows.clear()
    fake.foreground_id = None
    fake.add_window("无意义", [FakeNode("custom", "", patterns=[])])
    payload = server.snapshot()
    assert payload["diagnostics"]["reason"] == "no_meaningful_nodes"
    server.session_close()

    # elevation_required
    fake.windows.clear()
    fake.foreground_id = None
    fake.add_window(
        "提权窗口",
        [FakeNode("button", "确定", patterns=["invoke"])],
        elevated=True,
    )
    payload = server.snapshot()
    assert payload["diagnostics"]["reason"] == "elevation_required"
    server.session_close()

    # window_minimized (explicit window token)
    fake.windows.clear()
    fake.foreground_id = None
    win = fake.add_window(
        "最小化窗口",
        [FakeNode("button", "确定", patterns=["invoke"])],
        minimized=True,
    )
    listing = server.window_list(include_minimized=True)
    ref = listing["windows"][0]["ref"]
    payload = server.snapshot(window=ref)
    assert payload["diagnostics"]["reason"] == "window_minimized"
    assert payload["window"]["minimized"] is True
    assert payload["snapshot"] == ""
    assert win.minimized is True
    server.session_close()

    # uia_unavailable
    fake.windows.clear()
    fake.foreground_id = None
    fake.add_window("UIA 不可用", [FakeNode("button", "确定", patterns=["invoke"])])
    fake.on_tree = lambda _b, w: TreeSnapshot(window_id=w.window_id, error="uia_unavailable")
    payload = server.snapshot()
    assert payload["diagnostics"]["reason"] == "uia_unavailable"
    fake.on_tree = None


def test_snapshot_invalid_arguments(wire, fake):
    fake.add_window("窗口", [FakeNode("button", "确定", patterns=["invoke"])])
    assert server.snapshot(mode="bogus")["error"]["code"] == "invalid_argument"
    assert server.snapshot(mode="vision")["error"]["code"] == "vision_unavailable"
    assert server.snapshot(mode="hybrid")["error"]["code"] == "vision_unavailable"
    assert server.snapshot(prefer="bogus")["error"]["code"] == "invalid_argument"
    assert server.snapshot(max_nodes=0)["error"]["code"] == "invalid_argument"
    assert server.snapshot(max_chars=10)["error"]["code"] == "invalid_argument"
    assert server.snapshot(window="bad")["error"]["code"] == "invalid_argument"
    assert server.snapshot(window="w99")["error"]["code"] == "window_not_found"
