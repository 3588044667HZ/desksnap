from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from desksnap import actions, inputs, server
from desksnap.audit import AuditLogger, sanitize_arguments
from desksnap.backends.base import RawNode, Rect, TreeSnapshot
from desksnap.backends.windows_uia import (
    CONTROL_TYPE_MAP,
    WindowsUiaBackend,
    _map_expand_state,
    _map_toggle_state,
    _parse_rect_value,
)
from desksnap.config import load_settings
from desksnap.errors import ToolError
from desksnap.policy import ensure_app_allowed, match_app, normalize_app_list
from desksnap.snapshot import node_line, tree_digest


# ---- config -------------------------------------------------------------
def test_config_defaults():
    settings = load_settings([])
    assert settings.transport == "http"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8766
    assert settings.path == "/mcp"
    assert settings.readonly is False
    assert settings.allow_coordinates is False
    assert settings.input_mode == "auto"
    assert settings.vision == "auto"
    assert settings.snapshot_max_nodes == 400
    assert settings.snapshot_max_chars == 12000
    assert settings.settle_timeout == 5.0
    assert settings.command_timeout == 60.0
    assert settings.audit_enabled is True
    assert settings.audit_dir.endswith("var")
    assert settings.artifact_dir.endswith("artifacts")
    assert settings.allow_apps == () and settings.deny_apps == ()


def test_config_cli_flags():
    settings = load_settings(
        [
            "--transport", "stdio",
            "--host", "0.0.0.0",
            "--port", "9000",
            "--path", "/custom",
            "--readonly",
            "--allow-coordinates",
            "--input-mode", "message",
            "--vision", "off",
            "--snapshot-max-nodes", "200",
            "--snapshot-max-chars", "5000",
            "--settle-timeout", "2.5",
            "--command-timeout", "30",
            "--no-audit",
            "--audit-dir", "D:/audit",
            "--artifact-dir", "D:/artifacts",
            "--allow-apps", "notepad.exe, calc.exe",
            "--deny-apps", "cmd.exe",
        ]
    )
    assert settings.transport == "stdio"
    assert settings.host == "0.0.0.0"
    assert settings.port == 9000
    assert settings.path == "/custom"
    assert settings.readonly is True
    assert settings.allow_coordinates is True
    assert settings.input_mode == "message"
    assert settings.vision == "off"
    assert settings.snapshot_max_nodes == 200
    assert settings.snapshot_max_chars == 5000
    assert settings.settle_timeout == 2.5
    assert settings.command_timeout == 30.0
    assert settings.audit_enabled is False
    assert settings.audit_dir == "D:/audit"
    assert settings.artifact_dir == "D:/artifacts"
    assert settings.allow_apps == ("notepad.exe", "calc.exe")
    assert settings.deny_apps == ("cmd.exe",)


def test_config_env_and_cli_override(monkeypatch):
    monkeypatch.setenv("DESKSNAP_PORT", "8977")
    monkeypatch.setenv("DESKSNAP_READONLY", "true")
    monkeypatch.setenv("DESKSNAP_ALLOW_COORDINATES", "1")
    monkeypatch.setenv("DESKSNAP_SETTLE_TIMEOUT", "1.25")
    monkeypatch.setenv("DESKSNAP_ALLOW_APPS", "a.exe,b.exe")
    monkeypatch.setenv("DESKSNAP_AUDIT", "false")
    settings = load_settings([])
    assert settings.port == 8977
    assert settings.readonly is True
    assert settings.allow_coordinates is True
    assert settings.settle_timeout == 1.25
    assert settings.allow_apps == ("a.exe", "b.exe")
    assert settings.audit_enabled is False
    overridden = load_settings(["--port", "9999", "--no-readonly", "--audit"])
    assert overridden.port == 9999
    assert overridden.readonly is False
    assert overridden.audit_enabled is True


@pytest.mark.parametrize(
    "argv",
    [
        ["--port", "0"],
        ["--port", "70000"],
        ["--transport", "grpc"],
        ["--input-mode", "bogus"],
        ["--vision", "bogus"],
        ["--path", "mcp"],
        ["--snapshot-max-nodes", "0"],
        ["--snapshot-max-nodes", "99999"],
        ["--snapshot-max-chars", "10"],
        ["--settle-timeout", "0"],
        ["--command-timeout", "-1"],
    ],
)
def test_config_invalid_values(argv):
    with pytest.raises(ValueError):
        load_settings(argv)


# ---- policy -------------------------------------------------------------
def test_normalize_app_list():
    assert normalize_app_list(None) == ()
    assert normalize_app_list("notepad.exe, calc.exe,,") == ("notepad.exe", "calc.exe")
    assert normalize_app_list(["A.exe", "a.exe", " b.exe "]) == ("A.exe", "b.exe")
    with pytest.raises(ToolError):
        normalize_app_list(["x" * 300])
    with pytest.raises(ToolError):
        normalize_app_list([f"a{i}.exe" for i in range(65)])


def test_match_app_rules():
    assert match_app("notepad.exe", r"C:\Windows\System32\notepad.exe", [], []) == (True, None)
    ok, reason = match_app("cmd.exe", "", [], ["cmd.exe"])
    assert ok is False and "deny_apps" in reason
    ok, _ = match_app("notepad.exe", "", [], ["notepad"])  # no .exe also matches
    assert ok is False
    assert match_app("notepad.exe", "", ["notepad"], [])[0] is True
    assert match_app("notepad.exe", "", ["notepad.exe"], [])[0] is True
    ok, reason = match_app("calc.exe", "", ["notepad.exe"], [])
    assert ok is False and "allow_apps" in reason
    # deny wins over allow
    assert match_app("notepad.exe", "", ["notepad.exe"], ["notepad.exe"])[0] is False
    # full path matching is case-insensitive
    exe = r"C:\Windows\System32\Notepad.exe"
    assert match_app("notepad.exe", exe, [r"c:\windows\system32\notepad.exe"], [])[0] is True
    assert match_app("notepad.exe", exe, [r"C:\Other\notepad.exe"], [])[0] is False
    # path entry cannot match without exe path
    assert match_app("notepad.exe", "", [r"C:\Windows\System32\notepad.exe"], [])[0] is False


def test_ensure_app_allowed_raises():
    ensure_app_allowed("notepad.exe", "", [], [])
    with pytest.raises(ToolError) as exc:
        ensure_app_allowed("notepad.exe", "", ["calc.exe"], [])
    assert exc.value.code == "policy_blocked"
    assert exc.value.to_payload()["ok"] is False
    assert exc.value.to_payload()["error"]["code"] == "policy_blocked"


# ---- audit --------------------------------------------------------------
def test_sanitize_arguments_redacts_sensitive_and_digests_text():
    args = {
        "session": "default",
        "ref": "e1",
        "value": "my-secret-value",
        "text": "typed text",
        "password": "hunter2",
        "token": "abc",
        "api_key": "k",
        "long": "x" * 3000,
    }
    sanitized = sanitize_arguments("fill", args)
    assert sanitized["session"] == "default"
    assert sanitized["ref"] == "e1"
    digest = sanitized["value"]
    assert digest["len"] == len("my-secret-value")
    assert digest["sha256"] == hashlib.sha256("my-secret-value".encode()).hexdigest()[:16]
    assert "my-secret-value" not in json.dumps(sanitized)
    assert sanitized["text"] == "typed text"  # only fill.value gets digest in fill tool
    assert sanitized["password"] == "***"
    assert sanitized["token"] == "***"
    assert sanitized["api_key"] == "***"
    assert sanitized["long"].endswith("…")
    assert len(sanitized["long"]) == 2001
    type_sanitized = sanitize_arguments("type", {"text": "secret typed", "ref": "e2"})
    assert type_sanitized["text"]["len"] == len("secret typed")
    assert "secret typed" not in json.dumps(type_sanitized)
    dialog_sanitized = sanitize_arguments("dialog", {"action": "accept", "text": "prompt-secret"})
    assert dialog_sanitized["text"]["len"] == len("prompt-secret")
    assert "prompt-secret" not in json.dumps(dialog_sanitized)
    snap_sanitized = sanitize_arguments("snapshot", {"window": "w1", "max_nodes": 10})
    assert snap_sanitized == {"window": "w1", "max_nodes": 10}


def test_audit_logger_writes_jsonl(tmp_path):
    logger = AuditLogger(str(tmp_path / "audit"), enabled=True)
    assert logger.enabled is True
    logger.record({"tool": "version", "ok": True, "agent": "local"})
    logger.record({"tool": "version", "ok": True, "agent": "local", "extra": "值"})
    files = list((tmp_path / "audit").glob("audit-*.jsonl"))
    assert len(files) == 1
    entries = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 2
    assert entries[0]["tool"] == "version"
    assert "ts" in entries[0]
    assert entries[1]["extra"] == "值"
    disabled = AuditLogger(str(tmp_path / "off"), enabled=False)
    disabled.record({"tool": "x"})
    assert not (tmp_path / "off").exists()


# ---- inputs helpers -----------------------------------------------------
def test_parse_chord():
    assert inputs.parse_chord("Enter") == ([], [(0x0D, False)])
    assert inputs.parse_chord("ctrl+s") == ([(0x11, False)], [(0x53, False)])
    assert inputs.parse_chord("Ctrl+Shift+Esc") == (
        [(0x11, False), (0x10, False)],
        [(0x1B, False)],
    )
    assert inputs.parse_chord("Alt+F4") == ([(0x12, False)], [(0x73, False)])
    assert inputs.parse_chord("a") == ([], [(0x41, False)])
    assert inputs.parse_chord("Down") == ([], [(0x28, True)])
    assert inputs.parse_chord("Win+D") == ([(0x5B, True)], [(0x44, False)])
    assert inputs.parse_chord("Control+Tab") == ([(0x11, False)], [(0x09, False)])
    for bad in ("", "   ", "Ctrl+", "+A", "Ctrl+A+B", "BogusKey", "Ctrl+Ctrl+A", "Ctrl", "Page Up"):
        with pytest.raises(ToolError) as exc:
            inputs.parse_chord(bad)
        assert exc.value.code == "invalid_argument"


def test_inputs_environment_helpers():
    state = inputs.desktop_state()
    assert isinstance(state, dict)
    assert isinstance(state.get("interactive"), bool)
    assert isinstance(inputs.is_elevated(), bool)
    assert inputs.process_integrity(__import__("os").getpid()) is not None
    monitors = inputs.list_monitors()
    assert monitors and all(m["width"] > 0 and m["height"] > 0 and m["dpi"] > 0 for m in monitors)
    mode = inputs.enable_dpi_awareness()
    assert mode in ("per_monitor_v2", "per_monitor_v1", "system_aware", "unaware")
    assert inputs.enable_dpi_awareness() == mode


# ---- snapshot/actions helpers ------------------------------------------
def test_node_line_attr_order_and_escaping():
    node = RawNode(
        control_type="edit",
        name='名"称\n第二行',
        value="v" * 300,
        is_password=True,
        patterns=["value", "toggle"],
        toggle_state="on",
        is_selected=True,
        expand_state="expanded",
        is_enabled=False,
        is_readonly=True,
        is_required=True,
        is_invalid=True,
        has_focus=True,
        live=True,
    )
    line = node_line(node, "e5")
    assert line.startswith("- edit ")
    assert "[e5]" in line
    assert "\\" in line and '\\"' in line and "\\n" in line
    attrs = ["value=", "type=", "checked", "selected", "expanded", "disabled", "readonly", "required", "invalid", "focused", "live"]
    positions = [line.index(attr) for attr in attrs]
    assert positions == sorted(positions)
    # non-password value truncated to 160 chars
    plain = RawNode(control_type="text", name="t", value="x" * 300)
    plain_line = node_line(plain, "e6")
    assert "…" in plain_line
    assert len(plain_line) < 250


def test_tree_digest_masks_password_and_detects_changes():
    root = RawNode(
        control_type="window",
        children=[
            RawNode(control_type="edit", name="pw", is_password=True, value="secret1", runtime_id=(1,), path=(0,)),
            RawNode(control_type="text", name="hello", runtime_id=(2,), path=(1,)),
        ],
    )
    tree = TreeSnapshot(window_id=1, root=root, total_nodes=2, visible_nodes=2)
    digest = tree_digest(tree, foreground_hwnd=10)
    root.children[0].value = "secret2"
    assert tree_digest(tree, foreground_hwnd=10) == digest  # password value masked
    root.children[1].name = "hello2"
    assert tree_digest(tree, foreground_hwnd=10) != digest
    digest2 = tree_digest(tree, foreground_hwnd=10)
    assert tree_digest(tree, foreground_hwnd=11) != digest2  # foreground change affects digest


def test_pattern_priority_and_labels():
    assert actions.pattern_priority("checkbox", {"invoke", "toggle", "legacy"}) == ["toggle", "invoke", "legacy"]
    assert actions.pattern_priority("listitem", {"invoke", "selectionitem", "toggle"}) == ["selectionitem", "invoke", "toggle"]
    assert actions.pattern_priority("treeitem", {"expandcollapse", "selectionitem"}) == ["selectionitem", "expandcollapse"]
    assert actions.pattern_priority("menuitem", {"invoke", "expandcollapse"}) == ["invoke", "expandcollapse"]
    assert actions.pattern_priority("combobox", {"invoke", "expandcollapse"}) == ["expandcollapse", "invoke"]
    assert actions.pattern_priority("button", {"legacy", "invoke"}) == ["invoke", "legacy"]
    assert actions._label_key("是(Y)") == "是"
    assert actions._label_key("否(&N)") == "否"
    assert actions._label_key("&OK") == "ok"
    buttons = [{"ref": "e1", "name": "是(Y)"}, {"ref": "e2", "name": "否(N)"}]
    assert actions.ActionRunner._choose_button(buttons, "accept")["ref"] == "e1"
    assert actions.ActionRunner._choose_button(buttons, "dismiss")["ref"] == "e2"
    ok_cancel = [{"ref": "e1", "name": "OK"}, {"ref": "e2", "name": "Cancel"}]
    assert actions.ActionRunner._choose_button(ok_cancel, "accept")["ref"] == "e1"
    assert actions.ActionRunner._choose_button(ok_cancel, "dismiss")["ref"] == "e2"
    weird = [{"ref": "e1", "name": "Button1"}, {"ref": "e2", "name": "Button2"}]
    assert actions.ActionRunner._choose_button(weird, "accept")["ref"] == "e1"
    assert actions.ActionRunner._choose_button(weird, "dismiss")["ref"] == "e2"
    single = [{"ref": "e1", "name": "好"}]
    assert actions.ActionRunner._choose_button(single, "dismiss")["ref"] == "e1"
    assert actions.ActionRunner._choose_button([], "accept") is None
    no_save = [{"ref": "e1", "name": "保存(&S)"}, {"ref": "e2", "name": "不保存(&N)"}, {"ref": "e3", "name": "取消"}]
    assert actions.ActionRunner._choose_button(no_save, "dismiss")["ref"] == "e2"
    assert actions.ActionRunner._choose_button(no_save, "accept")["ref"] == "e1"
    with_cancel = [{"ref": "e1", "name": "保存(&S)"}, {"ref": "e2", "name": "取消"}]
    assert actions.ActionRunner._choose_button(with_cancel, "dismiss")["ref"] == "e2"


def test_windows_uia_pure_helpers():
    rect = _parse_rect_value((10.4, 20.6, 100.2, 30.6))
    assert rect == Rect(10, 21, 100, 31)

    class LegacyRect:
        left = 5
        top = 6
        right = 25
        bottom = 36

    assert _parse_rect_value(LegacyRect()) == Rect(5, 6, 20, 30)
    assert _parse_rect_value(None) is None
    assert _parse_rect_value("bad") is None
    assert _map_toggle_state(0) == "off" and _map_toggle_state(1) == "on" and _map_toggle_state(2) == "indeterminate"
    assert _map_expand_state(1) == "expanded" and _map_expand_state(0) == "collapsed"
    assert CONTROL_TYPE_MAP[50000] == "button"
    assert CONTROL_TYPE_MAP[50004] == "edit"
    assert CONTROL_TYPE_MAP[50030] == "document"
    assert CONTROL_TYPE_MAP[50041] == "dialog"
    risky = WindowsUiaBackend._is_risky_invoke
    assert risky(None, "Win32", "Button") is True
    assert risky(None, "WinForm", "anything") is True
    assert risky(None, "XAML", "Button") is False
    assert risky(None, "WPF", "Button") is False
    assert risky(None, "", "WindowsForms10.BUTTON") is True


def test_mcp_tool_layer_roundtrip(wire, fake):
    import anyio

    result = anyio.run(server.mcp.call_tool, "version", {})
    assert result.is_error is False
    structured = result.structured_content
    inner = structured.get("result", structured)
    assert inner == {"ok": True, "name": "desksnap", "version": "0.1.0"}


def test_cli_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        server.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "--port" in out and "--transport" in out and "--allow-coordinates" in out


def test_cli_invalid_value_exits_with_config_error():
    with pytest.raises(SystemExit) as exc:
        server.main(["--port", "0"])
    assert exc.value.code != 0
    assert "配置错误" in str(exc.value)
