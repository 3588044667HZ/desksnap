# desksnap

Desktop Semantic Snapshot MCP —— 让 LLM 用 **token 映射操作系统元组件** 来操作电脑，而不是生成点击坐标。

desksnap 参考本地 `F:\selsnap` 的语义快照 / ref / 动作观测设计，把操作系统原生的可访问性树（Windows UI Automation 优先）裁剪成 token 化的文本快照：

> **借鉴边界**：只借鉴 `selsnap` 的设计思路；Web DOM/ARIA 与桌面 UIA 平台不同，**不能照搬**其实现、默认值或经验结论，需按桌面原生问题具体分析（详见 `docs/SPEC.md` §4.1 与 `docs/decisions.md`）。

- 快照里的每个可操作/有内容节点都带稳定 token（`e12`、窗口 `w1`；视觉兜底 `vN` 属 M3）
- LLM 只输出 `click(ref="e12")` / `fill(ref="e15", value="...")`，**不预测坐标**
- 工具内部把 token 解析回真实控件，优先调用 UIA 原生 Pattern（Invoke / Value / Toggle / SelectionItem / ExpandCollapse 等）
- 坐标只是工具内部回退实现细节；`click_at` 默认禁用
- 动作后自动 settle + diff + stale 检测，超时返回 `partial: true` 而不是硬失败
- 密码/敏感输入脱敏，默认只读开关、应用 allow/deny、审计日志

## 状态

**M0（只读 UIA 核心）与 M1（token 动作 + 观测闭环）已实现。**

- 26 个 MCP 工具已注册；单元测试（fake `DesktopBackend`）全绿
- 真实 Windows UIA 后端已在交互式桌面上通过完整冒烟：`smoke_m0.py`（12 PASS）与 `smoke_m1.py`（16 PASS，含真实键盘 type/press、hover/滚轮、message 输入模式、记事本 fill/type、计算器仅用 token 完成 `1+2=3`、对话框 `dialog_open`/`dialog`/`auto_dialog`、`stale_ref`、settle partial）
- **第一层无交互桌面降级已实现**：RDP 断开/锁屏（无可用输入桌面）时自动切换为窗口消息输入（`--input-mode auto|message|sendinput`），UIA Pattern 照常工作，`window_focus` 返回逻辑选中 + `partial`，可继续操作 Win32/WinForms/记事本类应用；`--simulate-headless` 可复现验证
- 未实现：第二层（虚拟显示器/console 会话保持 Active，用于唤醒被挂起的 UWP 等）、M2（Bearer 鉴权/agent ACL/高危确认/空闲回收）、M3（vision/OCR/Set-of-Marks）、M4（macOS/Linux）

## 文档

- [docs/SPEC.md](docs/SPEC.md) — 完整规格与 §18 实现备注
- [docs/decisions.md](docs/decisions.md) — M0/M1 实现期 ADR（UIA 绑定、线程/COM、token 代际、快照裁剪、Win32 Invoke helper、模态检测、SendInput、settle、安全与已知限制）
- [guide.md](guide.md) — 开发约束与工作流程
- [docs/KICKOFF_PROMPT.md](docs/KICKOFF_PROMPT.md) — 启动提示词

## 环境与安装

要求 Windows 10/11、Python 3.11+、交互式桌面（真实输入需要）。

```powershell
E:\python311\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
# 若 pip build isolation 拉取 setuptools>=68 超时：
.venv\Scripts\python.exe -m pip install --upgrade setuptools wheel
.venv\Scripts\python.exe -m pip install --no-build-isolation -e . --no-deps
```

（`pyproject.toml` 将 `pytest` 列入依赖，以便按 `guide.md` 的流程在 `.venv` 里直接运行测试。）

## 启动 MCP 服务

默认 Streamable HTTP，端口 `8766`（避开 selsnap 的 `8765`），路径 `/mcp`：

```powershell
.venv\Scripts\desksnap.exe --port 8766
# 端点：http://127.0.0.1:8766/mcp
```

也支持 stdio：

```powershell
.venv\Scripts\desksnap.exe --transport stdio
# 或 python -m desksnap.server --transport stdio
```

常用参数（环境变量前缀 `DESKSNAP_`，如 `DESKSNAP_PORT`、`DESKSNAP_READONLY`）：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--transport` | `http` | `http` 或 `stdio` |
| `--host` / `--port` / `--path` | `127.0.0.1` / `8766` / `/mcp` | HTTP 监听设置 |
| `--readonly` / `--no-readonly` | 关 | 默认会话只读（动作类工具返回 `forbidden`） |
| `--allow-coordinates` | 关 | 开启 `click_at` 坐标逃生口（默认 `policy_blocked`） |
| `--input-mode` | `auto` | `auto`：交互桌面用 SendInput，RDP 断开/锁屏自动用窗口消息；`message`：始终窗口消息（不抢焦点）；`sendinput`：始终物理输入 |
| `--snapshot-max-nodes` / `--snapshot-max-chars` | `400` / `12000` | 快照预算 |
| `--settle-timeout` | `5.0` | 动作后 settle 上限（秒） |
| `--command-timeout` | `60.0` | 单次工具调用上限（秒） |
| `--audit` / `--no-audit` | 开 | JSONL 审计（`<audit-dir>/audit-YYYY-MM-DD.jsonl`） |
| `--audit-dir` / `--artifact-dir` | `var/` / `var/artifacts` | 运行产物目录 |
| `--allow-apps` / `--deny-apps` | 空 | 逗号分隔的新会话默认应用白/黑名单（deny 优先） |
| `--vision` | `auto` | 仅记录配置；M0/M1 的 vision 未实现（`health.vision_mode` 为 `off (M3)`） |

鉴权（`--token` / `--tokens-json`）与 agent ACL 属于 M2，当前未暴露（避免“配置了但未校验”的误解）。

## 测试与真实冒烟

单元测试（fake `DesktopBackend`，无需真实桌面）：

```powershell
.venv\Scripts\python.exe -m pytest -q
```

真实 Windows 冒烟（需要交互式桌面；会启动/清理自己的 WinForms fixture、记事本、计算器）：

```powershell
.venv\Scripts\python.exe scripts\smoke_m0.py
.venv\Scripts\python.exe scripts\smoke_m1.py
```

冒烟输出 `[PASS]` / `[FAIL]` / `[SKIP]`，退出码：

- `0`：全部 PASS
- `1`：存在 FAIL
- `2`：没有 FAIL 但存在 SKIP（例如 RDP 断开/锁屏导致 `OpenInputDesktop` 失败，或 UWP 计算器被系统挂起）——SKIP 项会明确打印原因，**不会假装通过**

说明：

- **交互式桌面**：两个脚本应得到全部 PASS（当前验证：`smoke_m0` 12 PASS，`smoke_m1` 16 PASS）。
- **真实无交互桌面（RDP 断开/锁屏）**：脚本自动进入第一层降级路径——`window_focus` 断言逻辑选中 + `partial`、`type/press/hover/scroll` 走窗口消息（`via="message"`）、记事本可用窗口消息输入、stale_ref/settle partial/对话框照常验证；仅 UWP 计算器（以及无交互桌面下可能被挂起的 UWP 记事本）会标记 SKIP，退出码 2 并打印原因（被挂起的 UWP 应用需要第二层 console/虚拟显示会话，第一层不覆盖）。
- **`--simulate-headless`**：在交互桌面上通过替换 `desktop_interactive` 判定模拟无交互桌面，验证同一降级路径（当前验证：`smoke_m0 --simulate-headless` 11 PASS / 1 SKIP，`smoke_m1 --simulate-headless` 14 PASS / 1 SKIP，SKIP 均为 UWP 计算器）。
- **`--input-mode message`**：`smoke_m1` 在交互式桌面中会额外用独立会话验证 `--input-mode message` 的真实窗口消息路径（type/press/hover/scroll/click_at）。

```powershell
.venv\Scripts\python.exe scripts\smoke_m0.py --simulate-headless
.venv\Scripts\python.exe scripts\smoke_m1.py --simulate-headless
```

## MCP 工具（26 个）

| 类别 | 工具 |
|---|---|
| 会话/自检 | `session_open(session="default", readonly=None, auto_dialog="off", allow_apps=None, deny_apps=None)`、`session_attach`、`session_list`、`session_close`、`health`、`version` |
| 观察（只读） | `desktop_info`、`window_list(include_minimized=False)`、`snapshot(window=None, mode="auto", prefer=None, max_nodes=None, max_chars=None)`、`query(text, control_type, automation_id, class_name, window, prefer="interactive", visible_only=True, exact=False, limit=20)`、`element_info(ref)`（唯一暴露 `rect` 的读工具）、`wait_for(...)`、`form_state(window=None)`、`screenshot(...)` |
| 动作（只读会话禁止） | `window_focus(window)`、`app_launch(target, args=None, wait_timeout=10)`、`click(ref, button="left", count=1)`、`fill(ref, value, verify=True)`、`type(ref=None, text="", submit=False)`、`press(keys, ref=None)`、`select(ref, option)`、`toggle(ref)`、`scroll(ref=None, direction="down", amount=600)`、`hover(ref)`、`dialog(action="accept", button_ref=None, text=None)`、`click_at(x, y, ...)`（默认 `policy_blocked`，仅 `--allow-coordinates`） |

所有工具返回 `{ok: true, ...}` 或 `{ok: false, error: {code, message, hint, details}}`；`session` 可省略，默认 `"default"`（首次调用自动创建）。

### 调用示例（全流程无坐标）

```text
> snapshot()
- window "DeskSnap Fixture" [w1] app="powershell.exe" pid=1234 focused
  - edit "Name input" [e1]
  - button "Greet" [e2]
  - checkbox "Agree to terms" [e3]
  - combobox "Color" [e4] value="Red"
  ...

> fill(ref="e1", value="Alice")
{ok: true, via: "value", value: "Alice", value_len: 5, verified: true, diff: ...}

> click(ref="e2")
{ok: true, via: "invoke", changed: true,
 diff: {updated: [{ref: "e5", before: "- text \"Waiting for greeting\" [e5]",
                          after:  "- text \"Hello, Alice\" [e5]"}]}, ...}

> click(ref="e8")   # 按钮打开模态对话框（auto_dialog=off）
{ok: false, error: {code: "dialog_open", details: {dialog: {type: "message_box",
  message: "Continue with this action?", buttons: [{ref: "e10", name: "是(Y)"}, {ref: "e11", name: "否(N)"}]}}}}

> dialog(action="dismiss")
{ok: true, dialog_action: {action: "dismiss", button: "否(N)", via: "invoke", ...}, snapshot: ...}
```

## 设计要点

- **token**：`wN`/`eN` 按 session 隔离；`eN` 单调递增不复用；同一元素在有效期内保持稳定 ref 以支持 diff。前台切换、窗口关闭/替换使旧代际 ref 失效并返回 `stale_ref`（自动附带最新快照）。
- **Pattern 优先**：`click` 按角色与 Pattern 选 Invoke/Toggle/SelectionItem/ExpandCollapse/Legacy，失败或无 Pattern 才内部鼠标兜底；`fill` 先 `ValuePattern.SetValue`，失败回退 `SendInput` Unicode 键盘；`select` 先 `ValuePattern`/`SelectionItem`，再展开查找列表项，最后键盘回退。
- **真实 UIA 取舍**（详见 `docs/decisions.md`）：
  - Win32/WinForms 的 `InvokePattern.Invoke` 会同步阻塞且可能卡在模态对话框里，因此这类 Invoke/Legacy 默认动作由短生命周期 helper 子进程（`python -m desksnap.invoker`）执行，actor 线程轮询其完成或新模态窗口；XAML/WPF 直接调用。
  - `IsDataValidForForm` 在 WinForms 不可靠（普遍返回 False），不用于 `invalid` 判定。
  - settle 用树摘要轮询（包含内容/状态/前台），超时返回 `partial: true`；无交互桌面下以动作前目标窗口为基线，不依赖 `GetForegroundWindow`。
  - 窗口枚举用 Win32 `EnumWindows` + DWM cloaked 过滤，UIA 用 `CacheRequest` + 递归 `FindAllBuildCache(Children)`。
- **无交互桌面降级（第一层）**：
  - 输入路由：`auto` 在 `OpenInputDesktop` 失败/前台为空时自动用窗口消息；`message` 始终用窗口消息。
  - 鼠标兜底 `click`（无 Pattern/右击/双击）→ `via="message"`（`BM_CLICK` 或 `WM_LBUTTON*/…` 发到控件 `NativeWindowHandle`）；无 HWND 控件返回 `not_actionable(reason="not_focusable")`。
  - `fill` ValuePattern 失败时 → `via="message"`（`WM_SETTEXT`/`EM_REPLACESEL` + `WM_GETTEXT` 校验）；`type` 向可编辑 HWND 追加文本（`via="message"`）；`press` 投递 `WM_KEYDOWN/WM_KEYUP`，对 edit/document 的 `Enter` 改为追加换行（避免误触发默认按钮）；`type/press` 在消息路径必须提供 `ref`。
  - `scroll` → `WM_MOUSEWHEEL/HWHEEL`、`hover` → `WM_MOUSEMOVE`、`click_at` → `WindowFromPoint` + 窗口消息，均 `via="message"`。
  - `window_focus` 返回 `focused:false, partial:true, headless:true` 且不使旧 token 失效；`screenshot` 用 `PrintWindow`+`GetDIBits` 渲染窗口（WinForms 实测可用）。
  - `health` / `desktop_info` 的 `input_route` 显示当前走 `sendinput` 还是 `message`。
- **安全默认**：`click_at` 默认禁用；`--readonly`/`readonly=True` 会话禁止所有动作类工具；`allow_apps`/`deny_apps` 按进程名或 exe 路径匹配（deny 优先）；`app_launch` 无 shell、仅允许 http/https/mailto URL；密码在快照/`fill` 返回/`form_state`/`element_info`/审计中脱敏；`fill`/`type`/`dialog.text` 审计仅记录长度与 sha256 前缀。

## 已知限制

- **第一层降级不覆盖 UWP 挂起**：RDP 断开/锁屏时 UWP/WinUI 应用（如计算器）会被系统挂起、UIA 树为空，需要第二层（虚拟显示驱动/`tscon` 保持 console 会话 Active）解决，本次未实现。
- 无交互桌面 / `message` 路径下：无 HWND 的 WPF/UWP/自绘控件无法接收窗口消息（返回 `not_actionable(reason="not_focusable")`）；`hover` 仅投递 `WM_MOUSEMOVE` 不保证 tooltip/菜单；`type/press` 无 `ref` 时无焦点可定位（返回 `not_focusable`）；`type(submit=True)`/`press("Enter")` 对 edit/document 追加换行而不是触发默认按钮（请点击提交按钮 token）。
- 交互式桌面下才验证真实键盘/鼠标输入、前台聚焦与 UWP 计算器；非交互桌面下这些由窗口消息降级或（UWP）SKIP。
- 模态对话框检测基于 Win32 类名 `#32770`/owner 被禁用等启发式；无 owner 的自绘模态窗口可能漏判；按钮选择对非标准文案有首/尾按钮回退。
- 鼠标兜底不检测窗口遮挡；`fill` 键盘兜底绕过 IME 组合（直接注入 Unicode）。
- Chromium/Electron 等大型或虚拟化 UIA 树受原始节点上限（4000）与快照预算（默认 400 节点 / 12000 字符）限制；`ApplicationFrameWindow` 空壳窗口返回 `no_uia_nodes`。
- 未实现：UIA 事件订阅（settle 使用轮询）、M2 安全/多 agent 运维、M3 视觉/OCR token、M4 跨平台。

## 非目标（首版）

- 不是纯截图 + 坐标预测的 computer-use agent
- 不替代 selsnap 处理浏览器网页 DOM/ARIA
- 不做游戏/反作弊绕过、验证码破解、远程桌面/VNC、任意 shell
