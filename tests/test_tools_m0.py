from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

from desksnap import server

from fake_backend import FakeNode, FakeNode as N


def _simple_window(fake, title="测试窗口", process="test.exe", pid=1000):
    return fake.add_window(
        title,
        [
            N("text", "保存说明", rect=(10, 50, 120, 20)),
            N("button", "保存", automation_id="saveBtn", class_name="Button", patterns=["invoke"], rect=(10, 10, 80, 30)),
            N("button", "保存为", automation_id="saveAsBtn", class_name="Button", patterns=["invoke"], rect=(100, 10, 80, 30)),
            N("edit", "搜索", value="find me", patterns=["value"], rect=(10, 80, 200, 28)),
            N("checkbox", "同意", patterns=["toggle"], rect=(10, 120, 20, 20)),
            N("edit", "密码框", value="secret-pass", is_password=True, patterns=["value"], rect=(10, 150, 200, 28)),
            N("button", "保存隐藏", class_name="Button", patterns=["invoke"], offscreen=True),
        ],
        pid=pid,
        process=process,
        exe_path=r"C:\Windows\System32\notepad.exe",
    )


def _snapshot_ref(payload, matcher):
    for line in payload["snapshot"].splitlines():
        if matcher in line:
            return line.split("[")[1].split("]")[0]
    raise AssertionError(f"no line matching {matcher!r} in:\n{payload['snapshot']}")


# ---- session lifecycle --------------------------------------------------
def test_session_lifecycle(wire, fake):
    _simple_window(fake)
    first = server.session_open()
    assert first["ok"] is True
    assert first["name"] == "default"
    assert first["reused"] is False
    assert first["readonly"] is False
    assert first["auto_dialog"] == "off"
    second = server.session_open()
    assert second["reused"] is True
    attach = server.session_attach()
    assert attach["ok"] is True and attach["name"] == "default"
    listing = server.session_list()
    assert listing["ok"] is True
    assert listing["count"] == 1
    closed = server.session_close()
    assert closed["ok"] is True
    assert closed["closed"]["closed"] is True
    assert server.session_attach()["error"]["code"] == "session_not_found"
    assert server.session_close()["error"]["code"] == "session_not_found"
    # default session auto-creates again on next observation
    snap = server.snapshot()
    assert snap["ok"] is True


def test_session_open_validation(wire, fake):
    _simple_window(fake)
    assert server.session_open(session="bad name")["error"]["code"] == "invalid_argument"
    assert server.session_open(session="work", auto_dialog="bogus")["error"]["code"] == "invalid_argument"
    opened = server.session_open(session="work", auto_dialog="accept", allow_apps=["test.exe"], deny_apps=["other.exe"])
    assert opened["ok"] is True
    assert opened["auto_dialog"] == "accept"
    assert opened["allow_apps"] == ["test.exe"]
    assert opened["deny_apps"] == ["other.exe"]
    # non-default session is not auto-created
    assert server.snapshot(session="missing")["error"]["code"] == "session_not_found"


def test_default_session_auto_created(wire, fake):
    _simple_window(fake)
    snap = server.snapshot()
    assert snap["ok"] is True
    listing = server.session_list()
    assert listing["count"] == 1
    assert listing["sessions"][0]["name"] == "default"


def test_readonly_session_forbids_actions(wire, fake):
    _simple_window(fake)
    opened = server.session_open(session="ro", readonly=True)
    assert opened["ok"] is True and opened["readonly"] is True
    snap = server.snapshot(session="ro")
    assert snap["ok"] is True
    ref = _snapshot_ref(snap, 'button "保存"')
    for result in (
        server.click(session="ro", ref=ref),
        server.fill(session="ro", ref=ref, value="x"),
        server.type_text(session="ro", ref=ref, text="x"),
        server.press(session="ro", keys="Enter"),
        server.select(session="ro", ref=ref, option="x"),
        server.toggle(session="ro", ref=ref),
        server.scroll(session="ro"),
        server.hover(session="ro", ref=ref),
        server.app_launch(session="ro", target="notepad.exe"),
        server.dialog(session="ro", action="accept"),
        server.window_focus(session="ro", window="w1"),
        server.click_at(session="ro", x=1, y=2),
    ):
        assert result["ok"] is False
        assert result["error"]["code"] == "forbidden", result
    # read-only observation tools still work
    assert server.desktop_info(session="ro")["ok"] is True
    assert server.window_list(session="ro")["ok"] is True
    assert server.query(session="ro", text="保存")["ok"] is True
    assert server.element_info(session="ro", ref=ref)["ok"] is True
    assert server.form_state(session="ro")["ok"] is True
    assert server.wait_for(session="ro", window_title_contains="测试", timeout=0.1)["ok"] is True


def test_global_readonly_setting_and_writable_override(wire_factory, fake):
    _simple_window(fake)
    wire_factory(readonly=True)
    snap = server.snapshot()
    ref = _snapshot_ref(snap, 'button "保存"')
    assert server.click(ref=ref)["error"]["code"] == "forbidden"
    opened = server.session_open(session="rw", readonly=False)
    assert opened["readonly"] is False
    snap_rw = server.snapshot(session="rw")
    ref_rw = _snapshot_ref(snap_rw, 'button "保存"')
    assert server.click(session="rw", ref=ref_rw)["ok"] is True


# ---- app policy ---------------------------------------------------------
def test_app_policy_allow_and_deny(wire, fake):
    _simple_window(fake, process="notepad.exe", pid=1000)
    # deny by process name
    server.session_open(session="deny", deny_apps=["notepad.exe"])
    snap = server.snapshot(session="deny")
    ref = _snapshot_ref(snap, 'button "保存"')
    blocked = server.click(session="deny", ref=ref)
    assert blocked["error"]["code"] == "policy_blocked"
    # observation is still allowed
    assert server.snapshot(session="deny")["ok"] is True
    # allow list without target
    server.session_open(session="allow", allow_apps=["calc.exe"])
    snap = server.snapshot(session="allow")
    ref = _snapshot_ref(snap, 'button "保存"')
    assert server.click(session="allow", ref=ref)["error"]["code"] == "policy_blocked"
    # allow list matches process name without .exe
    server.session_open(session="allow2", allow_apps=["notepad"])
    snap = server.snapshot(session="allow2")
    ref = _snapshot_ref(snap, 'button "保存"')
    assert server.click(session="allow2", ref=ref)["ok"] is True
    # deny wins over allow
    server.session_open(session="both", allow_apps=["notepad.exe"], deny_apps=["notepad.exe"])
    snap = server.snapshot(session="both")
    ref = _snapshot_ref(snap, 'button "保存"')
    assert server.click(session="both", ref=ref)["error"]["code"] == "policy_blocked"
    # full path match
    server.session_open(session="path", allow_apps=[r"C:\Windows\System32\notepad.exe"])
    snap = server.snapshot(session="path")
    ref = _snapshot_ref(snap, 'button "保存"')
    assert server.click(session="path", ref=ref)["ok"] is True
    server.session_open(session="wrongpath", allow_apps=[r"C:\Other\notepad.exe"])
    snap = server.snapshot(session="wrongpath")
    ref = _snapshot_ref(snap, 'button "保存"')
    assert server.click(session="wrongpath", ref=ref)["error"]["code"] == "policy_blocked"


# ---- desktop_info / window_list ----------------------------------------
def test_desktop_info(wire, fake):
    _simple_window(fake)
    payload = server.desktop_info()
    assert payload["ok"] is True
    assert payload["foreground"]["ref"] == "w1"
    assert payload["foreground"]["title"] == "测试窗口"
    assert payload["window_count"] == 1
    assert payload["process"]["pid"] == os.getpid()
    assert payload["input_backend"] == "fake"
    assert payload["uia_available"] is True
    assert payload["vision"] == {"available": False, "mode": "off (M3)"}
    assert payload["monitors"][0]["primary"] is True
    assert payload["dpi_awareness"] == "per_monitor_v2"
    assert payload["desktop_interactive"] is True
    assert payload["pending_dialog"] is False
    assert "rect" not in json.dumps(payload).casefold()


def test_desktop_info_no_window(wire):
    payload = server.desktop_info()
    assert payload["ok"] is True
    assert payload["foreground"] is None
    assert payload["window_count"] == 0


def test_window_list_tokens_and_minimized(wire, fake):
    a = fake.add_window("窗口A", [N("button", "A", patterns=["invoke"])], pid=1, process="a.exe")
    b = fake.add_window(
        "窗口B", [N("button", "B", patterns=["invoke"])], pid=2, process="b.exe", minimized=True
    )
    first = server.window_list()
    assert [w["ref"] for w in first["windows"]] == ["w1"]
    assert first["windows"][0]["focused"] is True
    second = server.window_list(include_minimized=True)
    assert [w["ref"] for w in second["windows"]] == ["w1", "w2"]
    assert second["windows"][1]["minimized"] is True
    assert second["windows"][1]["focused"] is False
    # tokens stay stable
    third = server.window_list(include_minimized=True)
    assert [w["ref"] for w in third["windows"]] == ["w1", "w2"]
    assert a.window_id != b.window_id


# ---- window_focus -------------------------------------------------------
def test_window_focus_by_token_and_title(wire, fake):
    fake.add_window("Notepad", [N("button", "A", patterns=["invoke"])], pid=1, process="a.exe")
    fake.add_window("Notepad - 额外", [N("button", "B", patterns=["invoke"])], pid=2, process="b.exe")
    listing = server.window_list()
    assert [w["ref"] for w in listing["windows"]] == ["w1", "w2"]
    # exact title match preferred over substring
    focused = server.window_focus(window="notepad")
    assert focused["ok"] is True
    assert focused["focused"] is True
    assert focused["partial"] is False
    assert focused["window"]["ref"] == "w1"
    by_token = server.window_focus(window="w2")
    assert by_token["ok"] is True
    assert by_token["window"]["ref"] == "w2"
    assert fake.windows[fake.foreground_id].title == "Notepad - 额外"


def test_window_focus_unknown_and_validation(wire, fake):
    fake.add_window("窗口", [N("button", "A", patterns=["invoke"])])
    assert server.window_focus(window="不存在")["error"]["code"] == "window_not_found"
    assert server.window_focus(window="")["error"]["code"] == "invalid_argument"
    assert server.window_focus(window="w0")["error"]["code"] == "invalid_argument"


def test_window_focus_partial_on_failure(wire, fake):
    fake.add_window("窗口A", [N("button", "A", patterns=["invoke"])])
    fake.add_window("窗口B", [N("button", "B", patterns=["invoke"])])
    fake.fail_focus = True
    result = server.window_focus(window="窗口B")
    assert result["ok"] is True
    assert result["focused"] is False
    assert result["partial"] is True
    assert result["hint"]


def test_window_focus_elevated_and_policy(wire, fake):
    fake.add_window("提权窗口", [N("button", "A", patterns=["invoke"])], elevated=True)
    result = server.window_focus(window="提权窗口")
    assert result["error"]["code"] == "elevation_required"
    fake.windows.clear()
    fake.foreground_id = None
    fake.add_window("窗口", [N("button", "A", patterns=["invoke"])], process="secret.exe")
    server.session_open(session="p", deny_apps=["secret.exe"])
    denied = server.window_focus(session="p", window="窗口")
    assert denied["error"]["code"] == "policy_blocked"


# ---- query --------------------------------------------------------------
def test_query_matching_and_prefer(wire, fake):
    _simple_window(fake)
    payload = server.query(text="保存")
    assert payload["ok"] is True
    assert payload["matched"] == 3
    assert payload["count"] == 3
    assert payload["truncated"] is False
    assert payload["window"]["ref"] == "w1"
    blob = json.dumps(payload, ensure_ascii=False)
    assert "rect" not in blob.casefold()
    for item in payload["results"]:
        assert item["ref"].startswith("e")
        assert "patterns" in item and "interactive" in item
        assert "x" not in item and "width" not in item
    # tree order puts text first; interactive preference moves buttons ahead
    in_order = server.query(text="保存", prefer="")
    assert in_order["results"][0]["role"] == "text"
    assert payload["results"][0]["role"] == "button"
    # exact matching
    exact = server.query(automation_id="saveBtn", exact=True)
    assert exact["matched"] == 1 and exact["results"][0]["name"] == "保存"
    partial = server.query(automation_id="save")
    assert partial["matched"] == 2
    # control_type / class_name / value search
    buttons = server.query(control_type="BUTTON")
    assert buttons["matched"] == 2  # offscreen hidden excluded by visible_only
    all_buttons = server.query(control_type="button", visible_only=False)
    assert all_buttons["matched"] == 3
    by_class = server.query(class_name="button")
    assert by_class["matched"] == 2
    by_value = server.query(text="find me")
    assert by_value["matched"] == 1
    assert by_value["results"][0]["role"] == "edit"
    assert by_value["results"][0]["value"] == "find me"
    # limit / truncation
    limited = server.query(text="保存", limit=1)
    assert limited["count"] == 1 and limited["matched"] == 3 and limited["truncated"] is True
    # password values are masked in query output
    pw = server.query(text="密码框")
    assert pw["matched"] == 1
    assert pw["results"][0]["value"] == "•••"
    assert pw["results"][0]["password"] is True
    assert "secret-pass" not in json.dumps(pw, ensure_ascii=False)


def test_query_tokens_are_actionable(wire, fake):
    _simple_window(fake)
    result = server.query(automation_id="saveBtn", exact=True)
    ref = result["results"][0]["ref"]
    clicked = server.click(ref=ref)
    assert clicked["ok"] is True
    assert clicked["via"] == "invoke"
    assert any(n.automation_id == "saveBtn" for n in fake.invoked)


def test_query_validation_and_empty_states(wire, fake):
    _simple_window(fake)
    assert server.query(limit=0)["error"]["code"] == "invalid_argument"
    assert server.query(limit=51)["error"]["code"] == "invalid_argument"
    assert server.query(limit=True)["error"]["code"] == "invalid_argument"
    assert server.query(prefer="bogus")["error"]["code"] == "invalid_argument"
    assert server.query(window="bad")["error"]["code"] == "invalid_argument"
    # minimized target
    fake.windows.clear()
    fake.foreground_id = None
    fake.add_window("最小化", [N("button", "保存", patterns=["invoke"])], minimized=True)
    server.window_list(include_minimized=True)
    res = server.query(window="w1")
    assert res["ok"] is True
    assert res["results"] == []
    assert res["diagnostics"]["reason"] == "window_minimized"
    # empty window
    fake.windows.clear()
    fake.foreground_id = None
    fake.add_window("空窗口", [])
    res2 = server.query(session="default")
    assert res2["results"] == []
    assert res2["diagnostics"]["reason"] == "no_uia_nodes"
    # no window at all
    fake.windows.clear()
    server.session_close()
    res3 = server.query()
    assert res3["ok"] is True
    assert res3["window"] is None
    assert res3["diagnostics"]["reason"] == "no_window"


# ---- element_info -------------------------------------------------------
def test_element_info_exposes_rect_and_states(wire, fake):
    _simple_window(fake)
    snap = server.snapshot()
    button_ref = _snapshot_ref(snap, 'button "保存"')
    info = server.element_info(ref=button_ref)
    assert info["ok"] is True
    assert info["ref"] == button_ref
    assert info["role"] == "button"
    assert info["name"] == "保存"
    assert info["automation_id"] == "saveBtn"
    assert info["patterns"] == ["invoke"]
    assert info["rect"] == {"x": 10, "y": 10, "width": 80, "height": 30}
    assert info["window"]["ref"] == "w1"
    assert info["ancestors"][0]["role"] == "window"
    assert info["ancestors"][0]["name"] == "测试窗口"
    assert info["states"]["enabled"] is True
    assert info["states"]["value"] is None
    # password masking
    pw_ref = _snapshot_ref(snap, "密码框")
    pw_info = server.element_info(ref=pw_ref)
    assert pw_info["states"]["value"] == "•••"
    assert pw_info["states"]["password"] is True
    assert "secret-pass" not in json.dumps(pw_info, ensure_ascii=False)


def test_element_info_stale_ref(wire, fake):
    window = _simple_window(fake)
    snap = server.snapshot()
    ref = _snapshot_ref(snap, 'button "保存"')
    button = next(n for n in fake._iter_nodes(window) if n.name == "保存")
    fake.remove_node(button)
    result = server.element_info(ref=ref)
    assert result["ok"] is False
    assert result["error"]["code"] == "stale_ref"
    assert "snapshot" in result["error"]["details"]
    assert server.element_info(ref="")["error"]["code"] == "invalid_argument"


# ---- health / version ---------------------------------------------------
def test_health_and_version(wire, fake):
    _simple_window(fake)
    version = server.version()
    assert version == {"ok": True, "name": "desksnap", "version": "0.1.0"}
    payload = server.health()
    assert payload["ok"] is True
    assert payload["name"] == "desksnap"
    assert payload["backend"] == "fake"
    assert payload["input_backend"] == "fake"
    assert payload["uia_available"] is True
    assert payload["port"] == 8766
    assert payload["snapshot_max_nodes"] == 400
    assert payload["snapshot_max_chars"] == 12000
    assert payload["allow_coordinates"] is False
    assert payload["vision_available"] is False
    assert payload["vision_mode"] == "off (M3)"
    assert payload["vision_setting"] == "auto"
    assert payload["sessions"] == 1
    fake.health_override = {"uia_available": False, "uia_error": "boom"}
    payload2 = server.health()
    assert payload2["uia_available"] is False
    assert payload2["uia_error"] == "boom"


# ---- click_at policy ----------------------------------------------------
def test_click_at_policy_blocked_by_default(wire, fake):
    _simple_window(fake)
    result = server.click_at()
    assert result["ok"] is False
    assert result["error"]["code"] == "policy_blocked"
    assert result["error"]["hint"]
    result2 = server.click_at(x=10, y=20)
    assert result2["error"]["code"] == "policy_blocked"
    assert fake.clicks == []


def test_click_at_enabled_with_flag(wire_factory, fake):
    _simple_window(fake)
    wire_factory(allow_coordinates=True)
    result = server.click_at(x=100, y=120)
    assert result["ok"] is True
    assert result["via"] == "mouse"
    assert result["x"] == 100.0 and result["y"] == 120.0
    assert fake.clicks == [(100, 120, "left", 1)]
    assert server.click_at(x=None, y=20)["error"]["code"] == "invalid_argument"
    assert server.click_at(x=True, y=20)["error"]["code"] == "invalid_argument"
    assert server.click_at(x=10, y=20, button="bogus")["error"]["code"] == "invalid_argument"
    assert server.click_at(x=10, y=20, count=3)["error"]["code"] == "invalid_argument"


# ---- screenshot ---------------------------------------------------------
def test_screenshot_success_and_formats(wire, fake):
    _simple_window(fake)
    result = server.screenshot()
    assert hasattr(result, "structured_content")
    meta = result.structured_content
    assert meta["ok"] is True
    assert meta["format"] == "png"
    assert meta["mime_type"] == "image/png"
    assert meta["window"]["ref"] == "w1"
    path = Path(meta["path"])
    assert path.is_file()
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == meta["sha256"]
    assert len(data) == meta["bytes"]
    image_content = result.content[0]
    assert base64.b64decode(image_content.data) == data
    # jpeg
    result_jpg = server.screenshot(format="jpeg", quality=70)
    assert result_jpg.structured_content["mime_type"] == "image/jpeg"
    assert result_jpg.structured_content["path"].endswith(".jpg")
    # ref crop
    snap = server.snapshot()
    ref = _snapshot_ref(snap, 'button "保存"')
    cropped = server.screenshot(ref=ref)
    assert cropped.structured_content["ref"] == ref
    assert cropped.structured_content["ok"] is True


def test_screenshot_errors(wire, fake):
    _simple_window(fake)
    bad = server.screenshot(annotate_tokens=True)
    assert bad.is_error is True
    assert bad.structured_content["error"]["code"] == "invalid_argument"
    bad_fmt = server.screenshot(format="bmp")
    assert bad_fmt.is_error is True
    assert bad_fmt.structured_content["error"]["code"] == "invalid_argument"
    fake.fail_screenshot = True
    failed = server.screenshot()
    assert failed.is_error is True
    assert failed.structured_content["error"]["code"] == "screenshot_failed"


# ---- audit --------------------------------------------------------------
def test_audit_records_and_redacts(wire, fake):
    _simple_window(fake)
    snap = server.snapshot()
    edit_ref = _snapshot_ref(snap, 'edit "搜索"')
    fill = server.fill(ref=edit_ref, value="super-secret-text")
    assert fill["ok"] is True
    server.type_text(text="typed-secret")
    server.session_open(session="audit-me")
    server.version()
    audit_dir = Path(server._settings.audit_dir)
    files = list(audit_dir.glob("audit-*.jsonl"))
    assert files, "expected audit file"
    lines = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines() if line.strip()]
    tools = [entry["tool"] for entry in lines]
    assert "snapshot" in tools and "fill" in tools and "type" in tools and "version" in tools
    raw = files[0].read_text(encoding="utf-8")
    assert "super-secret-text" not in raw
    assert "typed-secret" not in raw
    fill_entry = next(entry for entry in lines if entry["tool"] == "fill")
    assert fill_entry["args"]["value"]["len"] == len("super-secret-text")
    assert "sha256" in fill_entry["args"]["value"]
    assert fill_entry["window_title"] == "测试窗口"
    assert fill_entry["ok"] is True
    assert fill_entry["duration_ms"] >= 0
    type_entry = next(entry for entry in lines if entry["tool"] == "type")
    assert type_entry["args"]["text"]["len"] == len("typed-secret")
    assert "sha256" in type_entry["args"]["text"]


def test_audit_can_be_disabled(wire_factory, fake):
    _simple_window(fake)
    settings, _ = wire_factory(audit_enabled=False)
    server.version()
    assert not Path(settings.audit_dir).exists() or not list(Path(settings.audit_dir).glob("audit-*.jsonl"))
    assert server.health()["audit_enabled"] is False

