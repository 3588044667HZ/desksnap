# desksnap 实现决策记录（ADR）

本文件记录 M0/M1 落地过程中的重要取舍。所有决策都用 `spikes/` 中的小实验或真实 Windows 行为验证过；Web/DOM 经验（selsnap）没有被直接照搬。

## ADR-001 UIA 绑定：comtypes + CUIAutomation8

- **决定**：直接用 `comtypes` 加载 `UIAutomationCore.dll` 类型库并创建 `CUIAutomation8`（失败时退回 `CUIAutomation`）；不引入 `pywinauto`/`uiautomation`。
- **理由**：spike 验证可以拿到 `RuntimeId`、`GetCurrentPattern`、`GetCachedPropertyValue`、`FindAllBuildCache`/`BuildUpdatedCache`、`CacheRequest`；`CUIAutomation8` 提供 `IsDialog`/`FullDescription` 等较新属性；依赖最少且完全可控。`pywinauto` 的 wrapper 重且隐藏 COM 细节，`uiautomation` 自带轮询与阻塞封装，难以做缓存与超时控制。
- **实现**：`backends/windows_uia.py`；`CacheRequest` 以 `TreeScope_Element` + `AutomationElementMode_Full` 批量缓存属性/Pattern 可用性；递归 `FindAllBuildCache(TreeScope_Children)` 遍历（实测 `TreeScope_Descendants` 对部分 UWP/XAML 返回 0，而 `Children` 稳定）。单窗口 280 节点 Explorer 遍历约 0.5s，WinForms/记事本约 30–100ms。
- **代价**：comtypes 首次会生成 `comtypes.gen` 缓存；helper 子进程首次启动略慢（约 0.4s）。

## ADR-002 线程、COM 与全局输入锁

- **决定**：每个 session 一个 actor worker 线程；backend 在 actor 线程内创建，UIA COM 对象只在该线程创建/使用。线程启动时尝试 `CoInitializeEx(MTA)`；若返回 `RPC_E_CHANGED_MODE`（线程已初始化）则继续使用，退出时只对由本线程成功初始化的 COM 调用 `CoUninitialize`。MCP 工具是同步函数（SDK 2.3 放到工作线程运行），内部通过 `actor.call(fn, timeout=command_timeout)` 提交到 actor 线程，不阻塞 MCP 事件循环。
- **全局输入锁**：`inputs.GLOBAL_INPUT_LOCK`（`RLock`）保护 `SendInput`、焦点切换、UIA `SetFocus`；`click/fill/type/press/hover/scroll` 的多步输入序列通过 `backend.input_guard()` 原子持有。UIA Pattern 读取/调用不加输入锁（不抢焦点），但 Win32 Invoke 见 ADR-006。
- **超时**：`actor.call` 超时返回 `timeout` 错误并保留 worker；M2 再按策略重建不健康 worker。worker 超时计数记录在 actor 上。

## ADR-003 窗口枚举、token 与代际（generation）

- **决定**：窗口枚举用 Win32 `EnumWindows`（可见、非 DWM cloaked、非 `WS_EX_TOOLWINDOW`、非系统外壳类、默认要求非空标题），进程名/exe 由 psutil 按 PID 缓存；比在整个桌面根上 UIA `FindAll(Descendants)`（实测 2s+）快一个数量级。`ApplicationFrameWindow` 的 UIA 内容根取其 `Windows.UI.Core.CoreWindow` 子元素（若有）。
- **token**：`wN` 按 session 隔离、按 HWND 稳定复用；标题变化不改 `wN`；窗口关闭后 `wN` 失效（`stale_ref`），HWND 被新进程复用时分配新 `wN`。`eN` 单调递增、永不复用；同一元素（`window_ref + RuntimeId`，无 RuntimeId 时用 `window_ref + 角色/标识符/路径`）在有效期内复用同一 `eN`，保证连续快照/动作 diff 稳定。
- **解析顺序**：校验代际/窗口存活 → 缓存句柄存活且 RuntimeId 匹配 → 全树按 RuntimeId 定位 → 描述符 + 子索引路径定位并校验 `ControlType + Name/AutomationId` → 失败 `stale_ref`（server 层自动附带最新快照、窗口信息与诊断）。
- **前台/代际**：每次快照/查询/动作开始时同步真实前台 HWND；前台变化时 `generation += 1` 并使旧代际所有 `eN` 过期（题设 SPEC §5.2 要求前台切换后旧 ref 失效）。弹窗抢前台也会导致旧 ref 失效，调用方需用返回的新快照/`dialog` 详情里的 token。

## ADR-004 快照采集：缓存、过滤与伪属性

- **决定**：CacheRequest 缓存 `ControlType/Name/AutomationId/ClassName/FrameworkId/Value/ValueIsReadOnly/ToggleState/SelectionItemIsSelected/ExpandCollapseState/IsEnabled/IsOffscreen/HasKeyboardFocus/IsPassword/BoundingRectangle/HelpText/IsRequiredForForm/LiveSetting/ItemStatus/FullDescription/IsDialog` 及 Pattern 可用性布尔属性；`IsDataValidForForm` 虽被缓存但不用于 `invalid` 判定——实测 WinForms proxy 对几乎全部控件都返回 `False`，据此会把所有控件误标为 invalid。
- **可见性**：`IsOffscreen=true`、矩形面积为 0 或祖先不可见的子树默认跳过（计入 `offscreen_nodes`，不进入树）；原始节点上限 4000、深度上限 24，超出标记 `raw_truncated`/`depth_truncated`；仅 `query(visible_only=False)` 使用 `include_offscreen=True` 重新采集。
- **密码**：`IsPassword=true` 的控件不读取/不保存 Value；渲染为 `value="•••" type="password"`。`fill` 内部校验可读取原始值但不写入返回值（返回 `•••` + `value_len`）、快照、`form_state` 或审计日志。

## ADR-005 快照渲染、折叠与预算

- **决定**：窗口行 `- window "标题" [w1] app="..." pid=... focused` 不计 eN（窗口用 wN）；子节点 `ControlType` 小写（42 个 UIA ControlTypeId 映射表），名称回退 `Name → HelpText → AutomationId → Value(非密码)`；名称截断 120、值截断 160 并转义引号/换行；属性固定顺序 `value type checked selected expanded disabled readonly required invalid focused live`。
- **保留/折叠**：交互 = Pattern ∈ {invoke,toggle,selectionitem,expandcollapse,rangevalue,scroll} 或 value 非只读或角色在交互集合；内容 = text/document/edit/listitem/dataitem/tabitem/menuitem/treeitem/hyperlink/image(有名) 且有名/值/密码；结构容器（window/dialog/tab/list/table/menu/menubar/toolbar/tree/datagrid/statusbar/titlebar/header）有名或有保留子节点则保留；其他容器（pane/group/custom 等）仅当有名称/交互/内容时保留，否则折叠并把子节点提升到同层。`prefer="interactive"` 在每层按交互优先稳定排序，保持层级。
- **预算**：窗口行与元素行都计入 `max_nodes`/`max_chars`；按先序截断并置 `stats.truncated=true`、`truncation_reason="budget"`；若有保留节点但没渲染出任何元素行，清空文本并返回 `diagnostics.reason="render_budget"`。诊断原因集合与 SPEC §6.4 一致（no_window/window_minimized/no_uia_nodes/all_offscreen/no_meaningful_nodes/render_budget/uia_unavailable/elevation_required）。
- **输出**：`snapshot` 返回 `mode:"uia"`（生效模式）与 `requested_mode`；`auto` 在 M0/M1 等价 `uia`；`vision`/`hybrid` 返回 `vision_unavailable`。`query`/`element_info` 的差异：`query` 永远不含 rect；只有 `element_info` 暴露 `rect`。

## ADR-006 Win32/WinForms `InvokePattern.Invoke` 会阻塞：helper 子进程

- **问题**：spike 发现 Win32/WinForms provider 的 `InvokePattern.Invoke` 同步阻塞约 2s；若按钮处理器打开模态对话框，调用会在对话框关闭前不返回，且会拖住**同进程**后续 UIA 调用（表现为 2s 超时 `0x80131505`）。`LegacyIAccessible.DoDefaultAction` 同类风险。
- **决定**：命中 `framework_id ∈ {Win32, WinForm}`、类名 `WindowsForms*` 或未知 framework 且类名属于 Win32 控件的 `invoke/legacy` 动作，交给短生命周期 helper 子进程执行：`python -m desksnap.invoker '<json>'`（传入 window_id、RuntimeId、路径、描述符、动作）。helper 重新解析元素并调用 Pattern，父进程（actor 线程）轮询 helper 退出与新模态窗口：若新对话框出现则立即进入 dialog 流程（helper 留在后台，对话框关闭后自然退出并被回收/在 session 关闭时终止）；若 helper 成功退出则进入 settle。XAML/WPF/UWP 的 Invoke 由框架异步派发，直接在 actor 线程调用。
- **代价与限制**：Win32 按钮每次点击多 ~0.4s 进程启动开销（被其固有 ~2s provider 延迟掩盖）；helper 仍受 UIA 可访问性限制；若某未知框架的 Invoke 实际会阻塞而没被归类为 risky，仍可能卡住到 `command_timeout`。

## ADR-007 模态对话框检测与处理

- **决定**：`WindowInfo.is_dialog` 由 Win32 启发式判定：类名 ∈ {`#32770`, `TaskDialog`, `TaskDialogIndirect`}，或存在 owner 且 owner 被禁用；`modal = is_dialog`。动作后只把**新出现**（不在动作前窗口集合中）且 `is_dialog` 的可见顶层窗口视为模态对话框；应用内 `role=dialog` 的子控件按普通节点处理，不触发 `dialog_open`。
- **dialog 详情**：注册对话框窗口 token 并渲染快照；按钮 = 对话框中**启用**的 `button` 节点（按先序，最多 12 个，跳过 titlebar 里的禁用关闭按钮）；message = 可见 text 名称拼接（≤500）；`type="message_box"` 当类为 `#32770` 且按钮 ≤4 且无 edit/combobox/list/listitem/tree/datagrid，否则 `"dialog"`。`auto_dialog="off"` 时返回 `dialog_open` 错误并把详情/窗口保留在 session 的 pending 状态（后续动作会先返回 `dialog_open` 提示先处理，除非对话框已被外部关闭）。
- **按钮选择**：名称归一化（去 `&` 与 `(Y)`/`（Y）` 快捷键后缀，casefold）后匹配中英文 accept/dismiss 词表；未命中时 accept 取第一个按钮、dismiss 取最后一个（仅一个按钮时两者相同）。`button_ref` 必须属于当前对话框窗口，否则 `invalid_argument`；`text` 会写入对话框内第一个可编辑字段（无字段则 `action_failed`）。
- **已知限制**：无 owner 且非标准类名的自绘模态窗口可能漏判；非标准按钮文案回退到首/尾按钮。

## ADR-008 输入兜底：SendInput Unicode 与绝对坐标

- **决定**：键盘文本兜底使用 `SendInput` + `KEYEVENTF_UNICODE` 逐 UTF-16 code unit 注入，不用剪贴板（避免篡改全局剪贴板与剪贴板竞态）；`\n`/`\r` 映射 Enter、`\t` 映射 Tab。按键组合解析支持修饰键（Ctrl/Alt/Shift/Win）+ 单个主键（Enter/Tab/Esc/方向键/F1-F24/字符等），带 extended 标志的键设置 `KEYEVENTF_EXTENDEDKEY`。鼠标移动/点击使用 `MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK`，将物理像素坐标归一化到虚拟桌面（多屏可用）；滚轮按 100px ≈ 1 notch（最多 20 notch/次）。
- **输入前置**：Pattern 失败回退鼠标前先用 Win32 `AttachThreadInput + BringWindowToTop + SetForegroundWindow` 聚焦目标窗口，重新读取 `BoundingRectangle` 再点中心；`fill` 键盘兜底先 `SetFocus`（失败则内部点击中心）再 `Ctrl+A` + 输入。焦点/输入都要求交互式输入桌面（`OpenInputDesktop` 为 `Default` 且有前台窗口；断开/锁屏时 `focus_failed` 或 `window_focus` 返回 `partial:true`）。
- **限制**：Unicode 注入绕过 IME 组合（能直接写 Unicode，但不走输入法候选）；未做窗口遮挡（covered）像素级检测；`type`/`press` 不保证目标控件是焦点控件（由调用方/ref 指定）。

## ADR-009 settle 与动作观测：树摘要轮询（暂不订阅 UIA 事件）

- **决定**：M1 不订阅 UIA event handler（COM 回调线程模型与生命周期复杂、仅 settle 阶段需要）；settle 采用：`WaitForInputIdle`（best effort）+ 轮询当前前台窗口的树摘要（哈希包含前台 HWND、节点计数、节点标识/角色/名称/值(密码掩码)/启用/焦点/勾选/选中/展开/Pattern/矩形），比 SPEC 的“节点数 + token 集合哈希”更强，能捕获名称/值/状态变化。稳定判定：摘要连续不变 ≥ `settle_quiet`（默认 0.3s），轮询间隔 0.1s；存在 pending helper invoke 时先等其结束或新对话框，结束后重置稳定基线。超时 `settle_timeout`（默认 5s）返回 `ok:true, partial:true, settle.timed_out:true`。
- **diff/完整快照**：diff 以 `eN → 渲染行文本` 对比，`change_ratio = (added+removed+updated)/(before+after 元素数)`；切窗、出现新窗口、变化比例 >50%（或之前无快照）时附完整 `snapshot` 与 `interactive_count/stats`；窗口标题变化计入 `diff.window_changed`。若 `after` 为空，结果附 `diagnostics`。
- **结果 `via` 取值**：`click` 为 `invoke | toggle | selection | mouse`（InvokePattern/Legacy→`invoke`，TogglePattern/ExpandCollapse→`toggle`，SelectionItem→`selection`）；`fill` 为 `value | keyboard`；`select` 为 `value | selection | keyboard`（+ item 的 `invoke/mouse`）；`scroll` 为 `pattern | wheel`；其余动作见返回值。

## ADR-010 安全默认、策略与审计

- **决定**：默认会话可写（否则 M1 默认流程不可用）；`--readonly` 使自动创建的默认会话只读，`session_open(readonly=...)` 可显式指定；只读会话对写工具（含 `window_focus`、`dialog`、`click_at`）返回 `forbidden`，观察类（`snapshot/query/element_info/desktop_info/window_list/wait_for/screenshot/form_state` 及 `session_*`/`health`/`version`）允许。`click_at` 默认 `policy_blocked`，仅 `--allow-coordinates` 开启（屏幕物理像素坐标，仅作逃生口）。
- **应用策略**：`allow_apps`/`deny_apps` 在会话打开时确定（默认可由 `--allow-apps/--deny-apps` 或环境变量提供），按进程名（可省 `.exe`）或完整 exe 路径大小写不敏感匹配；deny 优先；仅动作（click/fill/type/press/select/toggle/scroll/hover/dialog/window_focus/click_at）与 `app_launch` 的 exe 目标受限，观察不受限。`app_launch` 仅允许 http/https/mailto 协议 URL，其他 scheme 返回 `policy_blocked`；exe 用 `subprocess.Popen(list, shell=False, stdin/stdout/stderr=DEVNULL)`，不经过 shell。
- **审计**：JSONL 记录到 `<audit-dir>/audit-YYYY-MM-DD.jsonl`；`fill.value`、`type.text`、`dialog.text` 只记 `{len, sha256前16位}`，敏感键名（password/token/secret/...）一律 `***`，不记录 `fill` 返回的明文值或对话框文本。`--no-audit` 可关闭。
- **文档化默认**：`--allow-coordinates` 关闭、应用 allow/deny 可用、审计默认开、click_at 默认拒绝；Bearer token/agent ACL/高危动作确认/空闲会话回收属于 SPEC M2，当前**未实现**（也未暴露 `--token/--tokens-json` 参数，避免“看似启用鉴权实则不校验”的误导）。

## ADR-011 错误语义与 M0/M1 边界偏好

- **决定**：`click/fill/...` 对禁用/不可见/最小化/只读分别返回 `not_actionable`（`details.reason=disabled|offscreen|readonly`）；`fill` 指向非可编辑角色时返回 `unsupported_action`；未知/过期 token 一律 `stale_ref` 并附最新快照。`wait_for` 超时遵循核心不变量 5：返回 `ok:true, matched:false, partial:true, timed_out:true, last_state, hint`（不硬失败）；`timeout` 错误码保留给 actor 调用超时。`window_focus` 超时/失败返回 `partial:true, focused:false, hint`（权限不足仍是 `elevation_required`）。`dialog` 找不到对话框返回 `dialog_not_open` 或 `dialog_lost`。
- **未实现/延后**：`hotkey` 不单独暴露（`press` 支持组合键）；`screenshot` 仅 png/jpeg、`annotate_tokens=True` 报错（M3）；`vision/hybrid` 报 `vision_unavailable`；`auto_dialog` 连续自动处理上限 3 个。

## ADR-012 非交互式桌面下的验证与已知限制

- 开发 spike 期间 RDP 会话从 Active 变为 Disc（`OpenInputDesktop` 失败 error=5、`GetForegroundWindow()==0`）。此时 WinForms fixture 与记事本的 UIA 读取、`ValuePattern.SetValue`、helper 进程 Invoke、Toggle/Selection/ExpandCollapse、对话框检测与 `dialog` 全部仍可验证；UWP 计算器在断开会话下 UIA 树为空（被系统挂起）。
- 因此 `scripts/smoke_m0.py` 在非交互式桌面会把前台聚焦、记事本/计算器快照标记为 `[SKIP]` 并以退出码 2 结束；`scripts/smoke_m1.py` 会运行可在后台验证的 Pattern 闭环，把真实键盘/鼠标输入、计算器 `1+2=3` 等标记 `[SKIP]` 并退出码 2——**不会输出 PASS**。
- 随后 RDP 会话重新连接（`desktop_state.interactive=True`），重新运行两个冒烟脚本：`smoke_m0.py` 12 PASS / 0 SKIP / 退出码 0（含 window_focus、记事本与 UWP 计算器快照）；`smoke_m1.py` 15 PASS / 0 SKIP / 退出码 0（含真实键盘 type/press、hover/滚轮、记事本 type、计算器仅用 token 完成 `1+2=3` 并校验显示文本）。
- 关闭清理：`SessionActor._close_backend` 在 actor 线程内先清空 `TokenRegistry` 的缓存 COM 句柄再调用 `backend.close()`/`CoUninitialize`，避免缓存的 UIA 接口指针在解释器退出时于主线程（非 COM 初始化线程）被 `Release`。
- 其余已知限制：Chromium/Electron 等应用 UIA 树可能很大或虚拟化（受 4000 原始节点/400 渲染预算限制）；`ApplicationFrameWindow` 空壳窗口返回 `no_uia_nodes`；不做窗口遮挡检测；未做 UIA 事件订阅；M2（Bearer/ACL/高危确认/空闲清理/worker 重建）与 M3（vision/OCR/Set-of-Marks）与 M4（macOS/Linux）未实现。
- 打包备注：`pyproject.toml` 将 `pytest` 放入依赖以匹配 `guide.md` 的 `pip install -e .` + `pytest` 流程；若新环境 pip build isolation 拉取 `setuptools>=68` 超时，可先 `pip install --upgrade setuptools wheel` 再 `pip install --no-build-isolation -e .`（README 已注明）。

## ADR-013 第一层无交互桌面降级：窗口消息输入（2026-12-15）

- **背景**：目标部署是「无显示器 + 经常断开 RDP 的远控主机」。断开/锁屏时 UIA 读取与 Pattern 动作仍可用，但 `SendInput`/前台聚焦/UWP 会失效。按用户要求只实现软件层（第一层），不依赖虚拟显示器/`tscon`（第二层）。
- **决定**：
  - 新增 `--input-mode auto|message|sendinput`（`DESKSNAP_INPUT_MODE`，默认 `auto`）。`auto` 在 `desktop_interactive()` 为 False 或 `input_mode=message` 时走窗口消息；`message` 模式允许在交互桌面上直接验证降级路径且不抢焦点。
  - 采集 `UIA_NativeWindowHandlePropertyId` 作为内部 `native_hwnd`（不暴露到 snapshot/query/element_info）。
  - 鼠标兜底：`PostMessage` 向控件 HWND 发送 `BM_CLICK`（类名含 button 的左键单击）或 `WM_MOUSEMOVE/WM_LBUTTON*/WM_RBUTTON*/WM_MBUTTON*`（`ScreenToClient` 客户区坐标）；双击发送 dblclk 消息。`click_at` 在消息路径用 `WindowFromPoint` 定位 HWND 后投递。
  - 键盘/文本兜底：`type` 用 `WM_GETTEXT` 读旧值 + `WM_SETTEXT`/`EM_REPLACESEL` 写回实现「末尾追加」，随后 `EM_SETSEL(len,len)` 把插入符移到末尾；`press` 用 `PostMessage(WM_KEYDOWN/WM_KEYUP)`（`MapVirtualKey` 生成扫描码与 lParam）。`fill` 的 ValuePattern 兜底用 `WM_SETTEXT`（失败退回 `EM_SETSEL(0,-1)+EM_REPLACESEL`），校验回退 `WM_GETTEXT`。
  - **实测修正**：
    1. 追加文本后若不移动插入符，后续 `PostMessage` 的 `VK_RETURN` 会把换行插到文本开头；已在 `append_text_hwnd` 后发送 `EM_SETSEL(len,len)`。
    2. 无真实焦点时向 WinForms 多行 TextBox `PostMessage(WM_KEYDOWN, VK_RETURN)` 会走 Form 的对话框键处理并触发 AcceptButton（实测误触发了 fixture 的 “Open Dialog” 模态框）。因此消息路径下 `press("Enter")` 对 edit/document 统一改为追加 `\r\n` 文本消息；提交表单应点击按钮 token（`type(submit=True)` 在消息路径同样遵循此规则）。
  - `window_focus`：`desktop_interactive=False` 时不做前台切换（不调用 `SetForegroundWindow`），返回 `focused:false, partial:true, headless:true` 与中文 hint；不递增 generation。
  - settle/观测：`observe_digest(window_id)` 支持指定窗口；`_finish_action` 在无交互桌面/message 路径以动作前目标窗口为 settle 基线与动作后快照；交互桌面且前台相对动作前发生变化时才跟随新前台（保留新窗口/自动对话框后的正确观测）。`sync_foreground_state` 在无交互桌面时传 `None` 避免前台 0/波动导致 token 误过期。
  - 截图：非交互桌面（或 ImageGrab 失败）退回 `PrintWindow(PW_RENDERFULLCONTENT→0)` + `GetDIBits` 生成 PIL 图像；实测无交互模拟下 WinForms 窗口 460×420 渲染出 126 种颜色（非黑屏）。
  - 冒烟：`smoke_m0/m1` 在真实无交互桌面自动执行降级断言（`window_focus` 逻辑 partial、type/press/hover/scroll 走 message、记事本 message 输入、stale_ref、settle partial、对话框等）；`--simulate-headless` 在交互桌面模拟同一路径。模拟验证结果：`smoke_m0 --simulate-headless` 11 PASS / 1 SKIP（UWP 计算器）；`smoke_m1 --simulate-headless` 14 PASS / 1 SKIP（UWP 计算器）；退出码 2 仅因 UWP 计算器在无交互桌面被挂起。交互桌面下 `smoke_m0` 12 PASS、`smoke_m1` 16 PASS（新增 message 输入模式真实窗口消息检查）。
- **限制/未覆盖**：UWP/WinUI 在断开 RDP 时挂起（UIA 树空），第一层无法恢复；无 HWND 的 WPF/UWP/自绘控件无法接收窗口消息，返回 `not_actionable(reason="not_focusable")` 并提示改用 Pattern/保持交互桌面；hover 仅投递 `WM_MOUSEMOVE` 不保证出现 tooltip/菜单；`type(ref=None)`/`press(ref=None)` 在无交互桌面无焦点概念，直接返回 `not_actionable(reason="not_focusable")`。
