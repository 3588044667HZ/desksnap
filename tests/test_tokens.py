from __future__ import annotations

from desksnap import server

from fake_backend import FakeNode


def _app(fake, title="应用A", process="a.exe", pid=1000, extra=None):
    children = [
        FakeNode("button", "确定", patterns=["invoke"], rect=(10, 10, 80, 30)),
        FakeNode("text", "状态", rect=(10, 50, 100, 20)),
    ]
    if extra:
        children.extend(extra)
    return fake.add_window(title, children, pid=pid, process=process)


def test_window_token_stable_across_title_change(wire, fake):
    window = _app(fake, title="旧标题")
    first = server.window_list()
    assert first["windows"][0]["ref"] == "w1"
    window.title = "新标题"
    window.root.name = "新标题"
    second = server.window_list()
    assert second["windows"][0]["ref"] == "w1"
    assert second["windows"][0]["title"] == "新标题"
    snap = server.snapshot(window="w1")
    assert snap["ok"] is True
    assert '- window "新标题" [w1]' in snap["snapshot"]


def test_window_closed_returns_stale_ref_with_latest_snapshot(wire, fake):
    win_a = _app(fake, "窗口A", "a.exe", 1000)
    win_b = _app(fake, "窗口B", "b.exe", 2000)
    fake.foreground_id = win_a.window_id
    server.window_list()
    snap_b = server.snapshot(window="w1")
    assert snap_b["window"]["title"] == "窗口A"
    ref = next(
        line.split("[")[1].split("]")[0]
        for line in snap_b["snapshot"].splitlines()
        if 'button "确定"' in line
    )
    fake.windows.pop(win_a.window_id)
    fake.foreground_id = win_b.window_id
    result = server.click(ref=ref)
    assert result["ok"] is False
    assert result["error"]["code"] == "stale_ref"
    details = result["error"]["details"]
    assert details["reason"] in ("window_closed", "foreground_changed")
    assert "snapshot" in details and details["snapshot"]
    assert details["window"]["title"] == "窗口B"
    # snapshot of a destroyed window token
    result2 = server.snapshot(window="w1")
    assert result2["ok"] is False
    assert result2["error"]["code"] == "stale_ref"
    assert "窗口已关闭" in result2["error"]["message"]


def test_window_token_not_found(wire, fake):
    _app(fake)
    assert server.snapshot(window="w42")["error"]["code"] == "window_not_found"
    assert server.window_focus(window="w42")["error"]["code"] == "window_not_found"
    assert server.snapshot(window="abc")["error"]["code"] == "invalid_argument"


def test_hwnd_reuse_allocates_new_window_token(wire, fake):
    win = fake.add_window("旧窗口", [FakeNode("button", "确定", patterns=["invoke"])], window_id=777)
    listing = server.window_list()
    assert listing["windows"][0]["ref"] == "w1"
    fake.windows.pop(777)
    fake.foreground_id = None
    fake.add_window(
        "新窗口", [FakeNode("button", "确定", patterns=["invoke"])], window_id=777, pid=3000
    )
    listing2 = server.window_list()
    assert listing2["windows"][0]["ref"] == "w2"
    assert win.window_id == 777
    assert server.snapshot(window="w1")["error"]["code"] == "stale_ref"


def test_foreground_switch_invalidates_old_refs(wire, fake):
    win_a = _app(fake, "窗口A", "a.exe", 1000)
    win_b = _app(fake, "窗口B", "b.exe", 2000)
    fake.foreground_id = win_a.window_id
    snap = server.snapshot()
    ref = next(
        line.split("[")[1].split("]")[0]
        for line in snap["snapshot"].splitlines()
        if 'button "确定"' in line
    )
    fake.foreground_id = win_b.window_id
    result = server.click(ref=ref)
    assert result["ok"] is False
    assert result["error"]["code"] == "stale_ref"
    assert result["error"]["details"]["snapshot"]
    assert "窗口B" in result["error"]["details"]["snapshot"]
    # switching back does not resurrect expired refs
    fake.foreground_id = win_a.window_id
    result2 = server.click(ref=ref)
    assert result2["ok"] is False
    assert result2["error"]["code"] == "stale_ref"


def test_resolve_falls_back_to_runtime_id_then_descriptor(wire, fake, monkeypatch):
    _app(fake)
    snap = server.snapshot()
    ref = next(
        line.split("[")[1].split("]")[0]
        for line in snap["snapshot"].splitlines()
        if 'button "确定"' in line
    )
    entry = fake.foreground_window()
    actor = server._registry.peek("default")
    token_entry = actor.registry.elements[ref]
    token_entry.handle = None  # simulate lost cached COM element
    calls = {"runtime": 0, "descriptor": 0}
    real_rt = fake.find_by_runtime_id
    real_desc = fake.find_by_descriptor

    def rt(*args, **kwargs):
        calls["runtime"] += 1
        return real_rt(*args, **kwargs)

    def desc(*args, **kwargs):
        calls["descriptor"] += 1
        return real_desc(*args, **kwargs)

    monkeypatch.setattr(fake, "find_by_runtime_id", rt)
    monkeypatch.setattr(fake, "find_by_descriptor", desc)
    result = server.click(ref=ref)
    assert result["ok"] is True, result
    assert calls["runtime"] == 1
    assert calls["descriptor"] == 0

    # Next time runtime id lookup fails -> descriptor/path fallback succeeds
    actor.registry.elements[ref].handle = None
    monkeypatch.setattr(fake, "find_by_runtime_id", lambda *a, **k: None)
    result2 = server.click(ref=ref)
    assert result2["ok"] is True, result2
    assert calls["descriptor"] == 1


def test_stale_ref_when_element_disappears_and_refs_not_reused(wire, fake):
    window = _app(fake)
    snap = server.snapshot()
    button = next(n for n in fake._iter_nodes(window) if n.control_type == "button")
    ref = next(
        line.split("[")[1].split("]")[0]
        for line in snap["snapshot"].splitlines()
        if 'button "确定"' in line
    )
    fake.remove_node(button)
    result = server.click(ref=ref)
    assert result["ok"] is False
    assert result["error"]["code"] == "stale_ref"
    assert "snapshot" in result["error"]["details"]
    assert "button" not in result["error"]["details"]["snapshot"]
    # new node gets a fresh ref greater than any previously issued
    window.root.children.append(FakeNode("button", "新按钮", patterns=["invoke"]))
    fake._prepare_window(window)
    snap2 = server.snapshot()
    new_ref = next(
        line.split("[")[1].split("]")[0]
        for line in snap2["snapshot"].splitlines()
        if 'button "新按钮"' in line
    )
    assert int(new_ref[1:]) > int(ref[1:])
    assert server.click(ref=ref)["error"]["code"] == "stale_ref"


def test_unknown_ref_is_stale_ref(wire, fake):
    _app(fake)
    server.snapshot()
    result = server.click(ref="e9999")
    assert result["error"]["code"] == "stale_ref"
    assert result["error"]["details"]["snapshot"]
    result2 = server.click(ref="")
    assert result2["error"]["code"] == "invalid_argument"

