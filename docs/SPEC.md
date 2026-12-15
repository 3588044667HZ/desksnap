# desksnap 规格说明书（SPEC）

- 版本：0.1（2026-12-15）
- 状态：M0 / M1 已实现（2026-12-15；实现备注见 §18，取舍见 `docs/decisions.md`）
- 项目路径：`F:\desksnap`
- 参考文献：`F:\selsnap`（仅借鉴语义快照、ref、动作观测、MCP 服务设计思想；平台不同不能照搬，见 §4.1）

## 1. 定位

`desksnap` 是一个给 LLM 使用的桌面自动化 MCP 服务。

它借鉴 `selsnap` 处理 Web 页面 ARIA/DOM 的方式，把操作系统原生的可访问性树（Windows UI Automation 优先）裁剪成 token 化的语义文本快照。LLM 看到的是由操作系统元组件构成的「角色 + 名称 + 状态 + 引用」列表，而不是截图，也不是像素坐标。借鉴的是设计思路而不是实现；Web 与桌面的平台差异见 §4.1。

**一句话：LLM 只做 token 选择，不做坐标预测。**

## 2. 背景与核心论点

当前常见的桌面 computer-use 方案是：

```text
截图 → LLM 生成点击坐标 (x, y) → 鼠标点击 → 再截图
```

这条路径绕了远路：

- 坐标依赖分辨率、DPI 缩放、窗口位置、多屏布局，非常脆弱。
- 每一步都要做视觉推理，token 开销大、延迟高。
- 点击后无法确定性地校验「点中的是什么」，也难以判断操作是否生效。
- 同一种控件换一个皮肤/主题，坐标就变了，但语义角色没变。

桌面 UI 的按钮、输入框、菜单、列表、标签页，本来就是由操作系统/UI 框架提供的**元组件**。Windows UI Automation（UIA）为这些元组件暴露了：

- 语义：`ControlType`、`Name`、`AutomationId`、`ClassName`、`HelpText`
- 状态：`IsEnabled`、`IsOffscreen`、`HasKeyboardFocus`、`Value`、`ToggleState`、`IsSelected`、`ExpandCollapseState`、`IsPassword`、`IsRequiredForForm`、`IsDataValidForForm`
- 能力（Pattern）：`Invoke`、`Value`、`Toggle`、`SelectionItem`、`ExpandCollapse`、`RangeValue`、`Scroll`、`Text`、`Window`

因此更 native 的做法是：**把元组件映射为 token**。LLM 输出 `click(ref="e12")`，工具内部把 `e12` 解析回真实控件，优先调用原生 Pattern，必要时才由工具自己计算控件中心坐标并发送鼠标事件。坐标始终是工具内部实现细节，不出现在 LLM 的决策输出里。

即使未来加入视觉兜底，也要保持同一原则：视觉检测结果会被标记为 **Set-of-Marks token**（`v1..vN`），LLM 仍然只选择 token，由工具换算成坐标；直接让 LLM 输出 `(x, y)` 的 `click_at` 只作为显式开启的逃生口。

## 3. 设计原则

1. **元组件优先**：能通过 UIA 语义完成的操作，不通过截图/坐标完成。
2. **Token 映射**：快照中的每个可操作/有内容节点都有稳定 `ref`（`eN`）；窗口用 `wN`；视觉兜底用 `vN`。所有动作只接受 token。
3. **原生能力优先**：`click` 优先 `Invoke/Toggle/SelectionItem/ExpandCollapse` Pattern；`fill` 优先 `ValuePattern.SetValue`；Pattern 不可用时才回退到内部坐标点击或键盘输入。
4. **文本快照，省 token**：只输出角色、名称、关键状态和 token；不快照整棵原始树；不输出坐标；节点数和字符数有预算。
5. **动作自带观测**：每个动作后等待界面稳定（settle），返回变更 diff；引用失效返回 `stale_ref` + 最新快照；窗口切换/大变化时返回完整快照。
6. **失败可解释**：超时返回 `partial: true` 而不是硬失败；空快照给出结构化诊断；错误包含 `code/message/hint/details`。
7. **安全默认**：只读模式、高危动作确认、密码脱敏、审计日志、坐标点击默认关闭。
8. **Windows 优先，后端可替换**：M0–M3 只做 Windows UIA；通过 `DesktopBackend` 协议预留 macOS AX 与 Linux AT-SPI 后端。

## 4. 与 selsnap 的概念映射

### 4.1 借鉴边界（重要）

> **平台不同，不能照搬 selsnap 的经验。**

`selsnap` 运行在浏览器 DOM/ARIA 上：节点是文档的一部分，可注入 JS、直接挂 `data-mcp-ref`、用 MutationObserver/网络事件做 settle、坐标由 Selenium 计算。桌面端这些前提都不成立：

- 元组件位于其他进程，通过 UIA COM 访问，存在跨进程开销、Provider 质量差异、虚拟化列表和属性缺失；
- 无法给控件打标记，token 必须保存在 Python 侧注册表并用 `RuntimeId`/描述符重新解析；
- 焦点与前台是全局资源，受 UIPI/提权、DWM、多屏/DPI、输入法影响；
- 没有 DOM 事件循环，settle 依赖 `WaitForInputIdle` + UIA 事件静默 + 树哈希稳定，且事件订阅本身有成本；
- 原生 Pattern 支持取决于控件/框架，很多场景需要工具内部鼠标/键盘兜底。

下表只表示概念对应关系，不表示实现等价。任何来自 selsnap 的经验都必须先验证在当前 Windows/UIA 场景是否成立，禁止直接照搬实现、默认值或结论；有分歧时按桌面原生问题具体分析并记录到 `docs/decisions.md`。

| selsnap（Web） | desksnap（桌面） |
|---|---|
| DOM / ARIA 语义树 | OS 可访问性树（Windows UIA；后续 AX / AT-SPI） |
| 页面 `doc_id` | 窗口 `wN` + 窗口/元素代际（generation） |
| 元素 `ref=e12` | 元组件 `ref=e12`（`RuntimeId` + 描述符兜底解析） |
| `snapshot(mode=auto/semantic/dom)` | `snapshot(mode=auto/uia/vision/hybrid)`（M0 只实现 `uia`/`auto`） |
| `query(prefer=interactive)` | 语义查询：名称/角色/AutomationId/ClassName，`prefer=interactive` |
| `click`（Selenium click + JS 兜底） | UIA Pattern + 工具内部鼠标点击兜底 |
| `fill` + `form_state` | `fill`（ValuePattern + 键盘兜底 + 校验）+ `form_state` |
| `type` / `press` | 真实键盘输入 `type` / `press` / `hotkey` |
| `navigate` / `reload` | `app_launch` / `window_focus` / `window_list` |
| `dialog` + `auto_dialog` | 模态对话框检测 + `dialog` + `auto_dialog` |
| `settle` + `diff` + `stale_ref` | 同左：事件静默 + 树 diff + 重新解析校验 |
| `page_info` | `desktop_info` |
| `network_logs` / `console_logs` | 不做（桌面没有等价通用接口，留给后续 ETW/WinEvent 可选） |
| `health` / `version` | 同左：UIA/输入/提权/多屏自检 |
| 空快照诊断 | 空快照诊断：`no_window` / `no_uia_nodes` / `all_offscreen` / `no_meaningful_nodes` / `uia_unavailable` / `elevation_required` 等 |

## 5. 领域模型

### 5.1 Session

- 一个 session 对应一个桌面操作上下文：token 注册表、窗口代际、策略（只读/允许应用/确认）、审计主体。
- 工具参数 `session` 可省略，默认 `"default"`，首次调用时自动创建默认会话。
- 每个 session 拥有独立 worker 线程执行 UIA COM 调用与输入动作；全局输入锁保证同一时刻只有一个 session 操作鼠标键盘（桌面是全局资源）。
- `session_open(name="default", readonly=False, auto_dialog="off", allow_apps=None, deny_apps=None)`；`session_close` / `session_list` / `session_attach`。
- 账号/权限模型 M2 再补：Bearer token → agent 身份，owner/共享/只读；借鉴 selsnap 的中间件思路并按桌面会话模型验证。

### 5.2 Window token（`wN`）

- 每个顶层可见窗口分配 `wN`，同一 session 内对同一 HWND 稳定复用；窗口关闭后 token 失效。
- `window` 记录：HWND、PID、进程名、标题、类名、矩形、是否前台、是否最小化、是否模态。
- 窗口元数据变化（标题改变）不改变 `wN`；窗口销毁后旧 `wN` 返回 `stale_ref`/`window_not_found`。
- 每次动作/快照绑定当前窗口代际；若目标窗口被关闭或前台窗口被切换，旧元素 ref 失效。

### 5.3 Element token（`eN`）

- `eN` 在 session 内单调递增，不复用。
- 注册表条目保存：
  - `ref`、`window_ref`
  - `runtime_id`（UIA RuntimeId，元素实例的首选标识）
  - 描述符：`process_id`、`control_type`、`automation_id`、`class_name`、`name`、`framework_id`
  - 路径兜底：从窗口根到元素的子索引路径（限制深度）
  - 能力缓存：支持的 Pattern 列表、是否密码框
  - `created_at` / `last_seen_generation`
- 解析顺序（`resolve(ref)`）：
  1. 校验窗口代际；窗口已销毁 → `stale_ref`。
  2. 缓存的 UIA 元素仍存活且 `RuntimeId` 匹配 → 直接使用。
  3. 从窗口根用 `RuntimeId` 定位（如果后端支持）。
  4. 用描述符/路径重新查找，并校验 `ControlType + Name/AutomationId` 一致。
  5. 视觉 token `vN` 从最近一次同窗口 vision 帧解析；帧失效则 `stale_ref`。
  6. 全部失败 → `stale_ref`，`details` 自动附带最新快照。
- 元素消失、窗口替换、控件重绘导致重新解析失败，都归为 `stale_ref`，提示重新 `snapshot`。

### 5.4 Snapshot

- 快照是某一时刻**当前窗口**（默认前台窗口）的裁剪树；`window="wN"` 可指定其他窗口。
- 返回：`mode`、`window`（当前窗口 token 与标题）、`snapshot`（文本）、`stats`、`diagnostics`（为空时）、`interactive_count`。
- 快照生成后登记本次出现的窗口与元素 token；未出现在快照中的旧 token 在下一次解析时仍可尝试解析，但 UI 变化后通常失效。

## 6. 快照规范

### 6.1 模式

- `uia`：只用 UI Automation。
- `auto`（默认）：先 `uia`；当 UIA 快照为空，或可见元素存在但 `interactive_count == 0` 且窗口可交互时，进入诊断；M3 起自动回退 `vision`（若启用）。M0/M1 的 `auto` 等价于 `uia`。
- `vision`（M3）：截图 + 本地 OCR/图标检测，生成 Set-of-Marks token `vN`；仍然只让 LLM 选 token。
- `hybrid`（M3，实验性）：同时返回 UIA token 与视觉 token，UI 优先。

### 6.2 UIA 采集规则

1. 根：目标窗口的 UIA `Window` 元素。默认前台窗口；最小化窗口返回 `window_minimized` 诊断。
2. 遍历：优先 `ControlView` walker；为空时可回退 `RawView` 再过滤；深度上限 24。
3. 可见性过滤：`IsOffscreen == true`、矩形面积为 0、祖先不可见 → 跳过。
4. 保留节点：
   - 可交互：支持 `Invoke/Toggle/Value(非只读)/SelectionItem/ExpandCollapse/RangeValue/Scroll` 任一 Pattern，或角色属于可交互集合；
   - 内容：`text/document/edit/listitem/dataitem/tabitem/menuitem/treeitem/hyperlink/image(有名称)`；
   - 结构：顶层 `window/dialog`、`tab`/`list`/`table`/`menu`/`menubar`/`toolbar` 等只保留有名称或包含保留子节点的项。
5. 折叠：无名称、无交互能力、无内容价值的 `pane/group/custom` 容器折叠掉，只展示其子节点。
6. 排序：保持 UIA 树先序；`prefer="interactive"` 时交互节点优先（用于 `query` 与可选快照排序）。
7. 预算：默认 `max_nodes=400`、`max_chars=12000`，超出截断并标记 `stats.truncated=true`。
8. 名称截断 120 字符，值截断 160 字符，不输出路径/坐标/原始句柄。
9. 密码框（`IsPassword=true`）：`value` 只显示 `•••`，永不输出真实值；`fill` 的返回值同样脱敏，只返回 `value_len`。

### 6.3 节点行格式

```text
- window "无标题 - 记事本" [w1] app="notepad.exe" pid=1234 focused
  - menuBar [e1]:
    - menuItem "文件" [e2]
    - menuItem "编辑" [e3]
  - edit "文本编辑器" [e5] value="hello" focused
  - button "保存" [e6]
  - button "取消" [e7] disabled
```

- 角色：`ControlType` 小写化（`Button` → `button`，`Edit` → `edit`，`CheckBox` → `checkbox`，`RadioButton` → `radiobutton`，`ComboBox` → `combobox`，`ListItem` → `listitem`，`MenuItem` → `menuitem`，`TabItem` → `tabitem`，`TreeItem` → `treeitem`，`Hyperlink` → `hyperlink`，`Slider` → `slider`，`Spinner` → `spinner`，`Text` → `text`，`Image` → `image`，`Window` → `window`，`DataItem` → `dataitem`，`Document` → `document`，其余小写）。
- 名称：`Name`；为空时依次尝试 `HelpText`、`AutomationId`、`Value`（非密码）；仍为空则省略。
- 状态属性（只输出非默认值）：`value="..."`、`focused`、`checked`、`selected`、`expanded`、`disabled`、`readonly`、`required`、`invalid`、`live`（频繁更新）等。
- `attrs` 顺序固定：`value type checked selected expanded disabled readonly required invalid focused`。
- 不输出坐标/rect；坐标只在 `element_info` 中提供，供调试或视觉对齐。

### 6.4 空快照诊断

`diagnostics = {empty: true, reason, hint, stats}`，reason：

- `no_window`：没有可用顶层窗口。
- `window_minimized`：目标窗口最小化。
- `no_uia_nodes`：窗口存在但 UIA 树为空（应用未实现/未开启可访问性）。
- `all_offscreen`：节点全部不可见。
- `no_meaningful_nodes`：有可见节点但没有可交互/有内容节点。
- `render_budget`：预算截断导致未渲染出内容。
- `uia_unavailable`：UIA 初始化失败。
- `elevation_required`：目标进程权限高于当前进程，无法访问 UIA/输入。
- `vision_unavailable`（M3）：vision 被关闭或 OCR 不可用。

hint 用中文，明确给出下一步（例如 `snapshot(mode="vision")`、`window_focus`、`wait_for`、以管理员身份运行等）。

## 7. 动作语义

### 7.1 `click(ref, button="left", count=1)`

1. 解析 ref，校验窗口代际/可见/启用/可交互；不可用返回 `not_actionable(reason=...)`。
2. Pattern 优先（按角色与 Pattern 选择）：
   - `InvokePattern`（按钮、链接、菜单项等）
   - `TogglePattern`（复选框等，按需）
   - `SelectionItemPattern`（列表项/标签页/单选项）
   - `ExpandCollapsePattern`（菜单/树节点）
   - `LegacyIAccessible.DoDefaultAction` 作为后备
3. Pattern 失败或无可用 Pattern：由工具读取元素 `BoundingRectangle`，滚动到可见区域后调用输入后端在中心点点击；双击/右键由输入后端处理。
4. 返回动作结果（含 `via: "invoke"|"toggle"|"selection"|"mouse"`）。
5. 永远不接受 LLM 传入的坐标。

### 7.2 `fill(ref, value, verify=True)`

1. 解析 ref，校验可编辑且非只读。
2. 首选 `ValuePattern.SetValue(value)`（`Value.IsReadOnly=false`）。
3. 若 ValuePattern 不可用或 `SetValue` 抛出异常：聚焦控件 → 全选 → 输入（`SendInput` Unicode 或剪贴板粘贴，按输入后端能力）→ 触发应用原生输入事件。
4. 校验：重新读取 `ValuePattern.CurrentValue` 或 `TextPattern.DocumentRange.GetText`；返回：
   - `value`（密码框为 `•••`，其他截断 200）
   - `value_len`
   - `verified`（当前值 === 期望值）
   - `validation_message`（若支持 `IsDataValidForForm`/`HelpText` 或附近错误文本）
   - `form_error`（同窗口/表单附近可识别的错误文本，尽力而为）
5. 校验不一致不直接报错，返回 `verified: false` + `verify_hint`；元素不存在/不可编辑才是错误。
6. `type` 保留给真实键盘序列（`type(ref=None, text=..., submit=False)`），逐字符/整段输入，不绕过键盘事件。

### 7.3 其他动作

- `press(keys, ref=None)`：发送按键/组合键（`Enter`、`Tab`、`Escape`、`Ctrl+S`、`Alt+F4` 等）。
- `hotkey(keys)`：`press` 的别名语义（组合键），M1 可并入 `press`。
- `select(ref, option)`：`SelectionItemPattern` 或 `ExpandCollapse` + 列表项 token；原生 `ComboBox` 优先。
- `toggle(ref)`：`TogglePattern`；返回切换后状态。
- `scroll(ref=None, direction="down", amount=600)`：`ScrollPattern` 优先，否则内部滚轮事件。
- `hover(ref)`：内部鼠标移动，用于触发菜单/提示。
- `dialog(action="accept"|"dismiss", button_ref=None, text=None)`：处理模态消息框；`button_ref` 可直接点对话框按钮 token。
- `dialog` 触发后若 `auto_dialog="off"`：动作返回错误 `dialog_open`，`details.dialog` 包含 `{window_ref, title, message, buttons:[{ref,name}]}`，并把窗口状态保留到下次调用；`auto_dialog="accept"|"dismiss"` 时自动处理并在结果中返回 `dialog_action`/`dialog`。
- 非原生模态（应用内 `role=dialog` 的窗口）按普通窗口/token 处理，不算 `dialog_open`。

### 7.4 Settle 与结果

- 动作前：`WaitForInputIdle`（best effort）+ 焦点检查。
- 动作后：
  1. 监听 UIA 事件（`StructureChanged`、`PropertyChanged`、`WindowOpened/Closed`、`FocusChanged`）静默 250–300ms；
  2. 两次快照摘要（节点数 + token 集合哈希）稳定；
  3. 默认 `settle_timeout=5s`，超时后仍返回 `ok: true, partial: true, settle.timed_out=true`，不硬失败。
- 结果字段：`action`、`ref`、`window`、`via`、`changed`、`diff{added,removed,updated,change_ratio}`；若窗口切换/新窗口出现/变化比例 > 50%，附完整快照。
- `stale_ref` 自动附最新快照（行为约定与 selsnap 一致，但重新解析机制按 UIA 原生实现）。

## 8. 工具接口（MCP）

所有工具返回 `{ok: true, ...}` 或 `{ok: false, error: {code, message, hint, details}}`。`session` 可省略，默认 `"default"`。

### 8.1 会话与自检

| 工具 | 说明 |
|---|---|
| `session_open(session="default", readonly=False, auto_dialog="off", allow_apps=None, deny_apps=None)` | 打开/复用会话；`auto_dialog`：`off` / `accept` / `dismiss` |
| `session_attach(session)` | 附加到已有会话 |
| `session_list()` | 列出会话 |
| `session_close(session)` | 关闭会话（释放 worker / 输入锁） |
| `health()` | 自检：UIA 可用性、输入后端、DPI 感知、多屏、提权限、vision/OCR 可用性 |
| `version()` | 名称与版本 |

### 8.2 观察

| 工具 | 说明 |
|---|---|
| `desktop_info(session="default")` | 当前前台窗口 `wN`、窗口数、进程、是否提权、显示器/DPI、输入后端、UIA/vision 可用性 |
| `window_list(session="default", include_minimized=False)` | 顶层窗口列表：`wN`、标题、进程、PID、是否前台/最小化 |
| `window_focus(session="default", window)` | `wN` 或标题子串；聚焦并等待可操作；超时返回 partial |
| `snapshot(session="default", window=None, mode="auto", prefer=None, max_nodes=None, max_chars=None)` | 返回当前窗口语义快照；M0 支持 `mode="auto"` / `"uia"` |
| `query(session="default", text=None, control_type=None, automation_id=None, class_name=None, window=None, prefer="interactive", visible_only=True, exact=False, limit=20)` | 语义查询：匹配 Name/Value(非密码)/HelpText/AutomationId；返回带 token 的候选列表与 `patterns` |
| `element_info(session="default", ref)` | 节点的 rect、角色、名称、状态、可用 Pattern、祖先链、窗口 token（唯一暴露 rect 的读工具，供调试） |
| `wait_for(session="default", window_title_contains=None, text=None, ref=None, state="visible", value=None, timeout=10, poll=0.2)` | 等待窗口/文本/ref 状态/值；`state`：`visible` / `enabled` / `gone` / `value`；超时返回 `timeout` + last_state |
| `screenshot(session="default", window=None, ref=None, annotate_tokens=False, format="png", quality=85)` | 调试/留档用；返回 MCP image + 路径 + sha256；不是主路径 |
| `form_state(session="default", window=None)` | 返回可见表单字段：ref、角色、类型、名称、值（密码脱敏）、checked、enabled、required、valid、help/error |

### 8.3 动作

| 工具 | 说明 |
|---|---|
| `app_launch(session="default", target, args=None, wait_timeout=10)` | 启动 exe / 已知应用 / 协议 URL，等待新窗口；超时返回 partial。受 allow/deny 策略限制 |
| `click(session="default", ref, button="left", count=1)` | token 点击；Pattern 优先，内部鼠标兜底 |
| `fill(session="default", ref, value, verify=True)` | 受控填充；ValuePattern 优先 + 键盘兜底 + 校验 |
| `type(session="default", ref=None, text="", submit=False)` | 真实键盘输入；`ref` 给出时先聚焦 |
| `press(session="default", keys, ref=None)` | 发送按键或组合键（支持 `Ctrl+S` 等） |
| `select(session="default", ref, option)` | 下拉框/列表项选择 |
| `toggle(session="default", ref)` | 切换复选框/开关 |
| `scroll(session="default", ref=None, direction="down", amount=600)` | 滚动容器或窗口 |
| `hover(session="default", ref)` | 悬停元素 |
| `dialog(session="default", action="accept"/"dismiss", button_ref=None, text=None)` | 处理模态对话框 |
| `click_at(session="default", x, y, button="left", count=1)` | **逃生口，默认禁用**；仅 `--allow-coordinates` 时可用，返回 `policy_blocked` 否则 |

### 8.4 工具调用示例

```text
> snapshot()
- window "Calculator" [w1] app="CalculatorApp.exe" pid=3320 focused
  - button "One" [e1]
  - button "Plus" [e2]
  - button "Two" [e3]
  - button "Equals" [e4]
  - text "Display is 0" [e5]

> click(ref="e1")   → diff: updated text "Display is 0" → "Display is 1"
> click(ref="e2")
> click(ref="e3")
> click(ref="e4")
> snapshot()
- window "Calculator" [w1] ...
  - text "Display is 3" [e5]
```

全流程没有坐标，也没有截图。

## 9. 架构

### 9.1 进程/线程模型

- 单进程 MCP 服务（Streamable HTTP 默认，`--transport stdio` 可选）。
- 每个 session 一个 actor worker 线程：串行执行工具调用；UIA COM 在该线程内初始化/使用（MTA 或后端要求的方式）。
- 全局 `input_lock`：鼠标/键盘输入与焦点切换串行，避免多 session 互相抢焦点。
- MCP 层不直接触碰 COM；通过 `actor.call(fn, timeout=command_timeout)` 提交，超时返回 `timeout`/`backend_dead` 提示。
- 长阻塞的 UIA 调用若超时，可标记 worker 不健康并按策略重建。

### 9.2 模块建议

```text
F:\desksnap
├─ pyproject.toml
├─ README.md
├─ AGENTS.md
├─ docs/
│  ├─ SPEC.md
│  ├─ KICKOFF_PROMPT.md
│  └─ decisions.md          # 实现期 ADR（按需）
├─ src/desksnap/
│  ├─ __init__.py           # __version__
│  ├─ server.py             # MCP 工具注册、鉴权、中间件、入口
│  ├─ config.py             # Settings / CLI / 环境变量
│  ├─ errors.py             # ToolError / 错误码 / to_payload
│  ├─ sessions.py           # SessionActor / SessionRegistry
│  ├─ tokens.py             # 窗口/元素 token 注册表与解析
│  ├─ snapshot.py           # UIA 树裁剪、文本渲染、诊断
│  ├─ actions.py            # Pattern 优先的动作管线 + settle/diff
│  ├─ inputs.py             # SendInput / 键盘鼠标底层
│  ├─ backends/
│  │  ├─ base.py            # DesktopBackend 协议
│  │  └─ windows_uia.py     # Windows UIA 实现
│  ├─ vision.py             # M3：截图 + OCR + Set-of-Marks token
│  ├─ policy.py             # 只读/应用 allow-deny/高危确认
│  └─ audit.py              # JSONL 审计与脱敏
├─ scripts/
│  ├─ smoke_m0.py           # 只读真实应用冒烟
│  └─ smoke_m1.py           # token 动作闭环冒烟
├─ tests/
└─ var/                     # 运行时产物（gitignore）
```

`DesktopBackend` 协议核心方法（示意）：

```python
class DesktopBackend(Protocol):
    def list_windows(self) -> list[WindowInfo]: ...
    def focus_window(self, window_id) -> bool: ...
    def get_tree(self, window_id, *, max_depth: int) -> RawNode: ...
    def resolve(self, ref_entry) -> ElementHandle | None: ...
    def patterns(self, handle) -> set[str]: ...
    def invoke(self, handle, action: str, **kwargs) -> ActionResult: ...
    def get_value(self, handle) -> str | None: ...
    def set_value(self, handle, value: str) -> bool: ...
    def bounding_rect(self, handle) -> Rect: ...
    def screenshot(self, window_id) -> bytes: ...
```

具体 UIA 绑定方式（`pywinauto(backend="uia")`、`uiautomation`、或直接 `comtypes` 绑定 `IUIAutomation`/`CUIAutomation8`）在 M0 开始前做一个小 spike 后记录到 `docs/decisions.md`。选择标准：性能/可控性/能拿到 RuntimeId 与 Pattern/维护成本。

### 9.3 Windows 实现要点

- 启动时设置 Per-Monitor-V2 DPI 感知；UIA 与截图统一使用物理像素。
- 优先用 `CUIAutomation8` 获取较新的属性（`FullDescription`、`IsDialog` 等）；属性批量用 `CacheRequest` 降低跨进程调用。
- 事件订阅与清理要成对；只在 settle 阶段需要事件，避免常驻高开销监听。
- 窗口模态检测：新的顶层窗口 + `WindowPattern`/`IsDialog`（若可用）+ 常见对话框类名（如 `#32770`）+ owner 被禁用等综合判断。
- UWP/WinUI 应用可能通过 `ApplicationFrameHost` 托管，窗口解析需取实际内容窗口；M0 先覆盖 Win32/WinForms/WPF/记事本/计算器，记录已知限制。
- 提权/UIPI：目标进程完整性级别高于当前进程时，UIA 访问或输入会被拒；返回 `elevation_required`，不要反复重试。

## 10. 安全与权限

- `readonly=True` 的 session 只允许观察类工具（`snapshot/query/element_info/desktop_info/window_list/wait_for/screenshot/form_state`）；动作类返回 `forbidden`。
- 应用策略：`allow_apps` / `deny_apps` 按进程名（可选路径）匹配；未在 allow 名单且设置 allow 时拒绝。
- 高危动作（尽力而为的启发式 + 配置）：删除文件、关机/重启、支付、发送消息/邮件、关闭未保存窗口等；命中时返回 `confirmation_required`，需要显式配置或 `confirm` 参数（M2 细化）。
- `click_at` 默认禁用（`--allow-coordinates` 开启）；生产建议保持关闭。
- 密码框与敏感值：快照/审计/日志中脱敏；`type`/`fill` 的文本在审计里只记录长度与 sha256 前缀（借鉴 selsnap audit 思路）。
- 审计 JSONL：时间、agent、session、工具、脱敏参数、耗时、结果、窗口标题/PID、ref、错误码。
- 不提供通用 shell 执行工具；`app_launch` 仅启动程序/协议，参数做长度与类型校验。

## 11. 错误协议

统一结构：`{ok: false, error: {code, message, hint, details}}`；`hint` 为中文、可操作建议。

错误码（核心）：

- 参数类：`invalid_argument`、`policy_blocked`、`confirmation_required`
- 会话类：`session_not_found`、`session_closed`、`forbidden`、`backend_dead`
- 引用/目标类：`stale_ref`、`not_actionable(reason=offscreen|disabled|not_focusable|covered|protected)`、`window_not_found`、`window_changed`、`app_not_found`、`app_launch_failed`、`focus_failed`
- 能力/环境类：`uia_unavailable`、`uia_timeout`、`elevation_required`、`vision_unavailable`、`unsupported_action`
- 动作/等待类：`action_failed`、`timeout`、`dialog_open`、`dialog_not_open`、`dialog_lost`、`query_failed`、`screenshot_failed`
- 服务类：`internal_error`

`partial: true` 不是错误；用于加载/启动/聚焦/settle 超时但仍有可用状态的情况。

## 12. 非目标（首版）

- 不把截图/坐标点击作为主接口；不做纯视觉 computer-use agent。
- 不覆盖浏览器网页内容（用 selsnap 的 DOM/ARIA 更合适）；但可操作浏览器窗口 chrome 与启用可访问性的内容（UIA 能看到的）。
- 不做游戏/反作弊绕过、验证码破解、远程桌面/VNC、任意 shell。
- 首版不做跨平台；macOS AX/Linux AT-SPI 在 M4。
- 不承诺 100% 应用兼容；对无 UIA 支持的应用通过诊断和 vision token 兜底（M3），并明确说明局限。

## 13. 里程碑

### M0：只读 UIA 核心（先做这个）

交付：

- 包骨架、`pyproject.toml`、CLI、config、errors、版本号。
- Windows UIA 后端（能列窗口、取 UIA 树、分配 `wN`/`eN`、解析 ref）。
- 工具：`session_open`、`session_close`、`desktop_info`、`window_list`、`window_focus`、`snapshot(mode=auto|uia)`、`query`、`element_info`、`health`、`version`。
- 快照渲染器 + 预算 + 诊断 + 统计；快照文本不含坐标。
- 单元测试（fake backend）+ 真实 Windows 冒烟脚本 `scripts/smoke_m0.py`（记事本/计算器/资源管理器只读）。

验收：

- 在记事本与计算器上，`snapshot` 返回带 `[eN]` 的语义文本，包含正确角色/名称/状态，且 `interactive_count > 0`。
- 对空白/无窗口/最小化/无权限等场景返回结构化诊断。
- `click_at` 返回 `policy_blocked`（默认禁用）。
- `pytest` 全绿；有交互式桌面时 `smoke_m0.py` 通过。

### M1：Token 动作 + 观测闭环

交付：

- `click`（Pattern 优先 + 内部鼠标兜底）、`fill`、`type`、`press`、`select`、`toggle`、`scroll`、`hover`、`form_state`。
- settle（事件静默 + 树稳定 + 超时 partial）、动作后 diff、窗口切换/大变化自动完整快照、`stale_ref` 附最新快照。
- `app_launch`、`wait_for`、`dialog`（基础模态检测与 off/accept/dismiss）。
- 真实冒烟 `scripts/smoke_m1.py`。

验收：

- 仅用 token，在计算器上完成 `1 + 2 = 3` 并校验显示文本。
- 在记事本上 `fill` 文本，`verified=true`，并校验读取值；`type` 走真实键盘。
- 关闭窗口后旧 ref 返回 `stale_ref` 并带最新快照。
- settle 超时返回 `partial: true`，不硬失败。
- 触发模态对话框时 `dialog_open` 含 type/message/按钮 token；`dialog` 可 accept/dismiss。

### M2：安全、多 agent 与运维

- Session ACL / Bearer 鉴权（借鉴 selsnap 模式，按桌面会话调整）、只读会话、应用 allow/deny、高危确认、审计 JSONL。
- `health` 完整自检、错误提示完善、空闲会话清理、超时 worker 恢复。
- 冒烟覆盖并发/只读/审计脱敏。

### M3：视觉 Token 兜底

- `snapshot(mode="vision")`：截图 → 本地 OCR/图标检测 → Set-of-Marks token `vN`；`annotate_tokens` 产物；`click(ref="vN")` 内部换算坐标。
- `mode="auto"` 在 UIA 为空/无交互时按配置回退 vision；`hybrid` 实验性。
- 多屏/DPI/窗口遮挡处理；本地 OCR（不联网）。冒烟：无 UIA 的自绘窗口/Electron 应用。

### M4：跨平台

- macOS Accessibility（AXUIElement）后端；Linux AT-SPI 后端；协议测试复用。

## 14. 测试策略

- 单元测试：fake `DesktopBackend` 驱动快照过滤/裁剪/渲染、token 注册/解析/失效、动作结果整形、settle 超时、错误映射、策略与审计脱敏。
- 集成/冒烟：Windows 交互式桌面上用记事本、计算器、资源管理器；脚本 `scripts/smoke_m*.py`，支持无桌面环境时跳过并明确输出。
- 回归重点：不出现坐标泄露到 snapshot/query；坐标默认禁用；密码不泄露；stale_ref 带新快照；动作后 diff 正确。
- 不要在测试里依赖固定屏幕分辨率或窗口位置。

## 15. 配置与默认值

CLI 参数（环境变量前缀 `DESKSNAP_`）：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--transport` | `http` | `http` 或 `stdio` |
| `--host` / `--port` / `--path` | `127.0.0.1` / `8766` / `/mcp` | 默认端口避开 selsnap 的 8765 |
| `--token` / `--tokens-json` | 无 | Bearer 鉴权（M2） |
| `--readonly` | 关 | 只读会话策略 |
| `--allow-coordinates` | 关 | 是否暴露可用的 `click_at` |
| `--vision` | `auto`（M3） | `off` / `auto` / `on` |
| `--snapshot-max-nodes` | `400` | 快照节点预算 |
| `--snapshot-max-chars` | `12000` | 快照字符预算 |
| `--settle-timeout` | `5.0` | 动作后 settle 上限（秒） |
| `--command-timeout` | `60.0` | 单次工具调用上限（秒） |
| `--audit` / `--no-audit` | 开 | JSONL 审计 |
| `--audit-dir` / `--artifact-dir` | `var/` | 运行产物 |

## 16. 待决问题（实现时用 spike/ADR 定）

1. UIA 绑定：直接 `comtypes` + `CUIAutomation8`，还是 `pywinauto`/`uiautomation`；标准是拿到 RuntimeId、Pattern、低延迟。
2. 事件监听实现与开销：UIA event handler 的线程模型与清理。
3. 模态对话框检测的可靠启发式（`IsDialog` 可用性、`#32770`、owner 禁用）。
4. `fill` 的键盘兜底：`SendInput` Unicode 还是剪贴板粘贴；输入法兼容策略。
5. M3 OCR/图标检测选型（必须本地、离线、可打包）。
6. 多 session 前台争用策略（全局输入锁 + 前台所有权的最小实现）。

## 17. 完成定义（MVP / M0+M1）

- LLM 仅通过 `snapshot/query` 返回的 token 即可在记事本和计算器上完成基础操作，全程无需生成坐标。
- 所有动作有可解释结果与校验；失败不静默；UI 变化有 diff 与 stale 处理。
- `pytest` 全绿，真实冒烟可复现；文档（README/Spec/ADR）同步。

## 18. 实现备注（M0 / M1，2026-12-15）

以下为实现落地时对细节的澄清与补充，不改变前述核心不变量。详细取舍与依据见 `docs/decisions.md`。

- **模式**：`snapshot(mode="auto"|"uia")` 生效模式均为 `uia`；结果返回 `mode: "uia"` 与 `requested_mode`。`vision`/`hybrid` 返回 `vision_unavailable`（M3）。
- **token 与代际**：`wN`/`eN` 按 session 隔离；前台 HWND 变化、目标窗口关闭或被替换都会使旧代际的元素 token 返回 `stale_ref`。`stale_ref` 的 `details` 自动包含 `snapshot`（最新快照文本）、`window`（当前前台窗口）与可用时的 `diagnostics`。
- **`via` 取值**：`click` 为 `invoke | toggle | selection | mouse`（InvokePattern/Legacy→`invoke`，TogglePattern/ExpandCollapse→`toggle`，SelectionItem→`selection`）；`fill` 为 `value | keyboard`；`select` 为 `value | selection | keyboard`（或展开项动作的 `invoke/mouse`）；`scroll` 为 `pattern | wheel`。
- **`fill` 错误语义**：只读 → `not_actionable(reason="readonly")`；非可编辑角色 → `unsupported_action`；禁用 → `not_actionable(reason="disabled")`；不可见/最小化 → `not_actionable(reason="offscreen")`。校验不一致返回 `ok: true, verified: false, verify_hint`，不报错。
- **`wait_for` 超时**：返回 `ok: true, matched: false, partial: true, timed_out: true, last_state, hint`（遵循不变量 5，不硬失败）；`timeout` 错误码用于 actor 调用超时。`state=gone` 在 ref 不存在/过期时立即匹配；其余状态遇到过期 ref 返回 `stale_ref`。
- **模态对话框**：`dialog_open` 的 `details.dialog` 为 `{type, window_ref, title, app, pid, message, buttons:[{ref,name}], snapshot}`；`buttons` 只包含启用的按钮。`auto_dialog` 自动处理时结果包含 `dialog`、`dialog_action`，连续自动处理上限 3 个。`dialog` 工具返回 `dialog_action`（含 `action/button/button_ref/via/dialog_closed/text_len`）。
- **`window_focus`**：属于写操作（只读会话返回 `forbidden`）；无法获得前台时返回 `ok: true, focused: false, partial: true, hint`；目标提权返回 `elevation_required`；应用策略拒绝返回 `policy_blocked`。
- **`query`**：`prefer` 可为 `"interactive"`（默认）或空；`exact` 同时作用于 `text/automation_id/class_name` 的匹配（默认大小写不敏感子串，`exact=true` 为大小写不敏感相等）；`visible_only=false` 时采集并返回 `IsOffscreen` 节点。
- **`window_list`**：只列出可见、非 cloaked、非 tool window、非系统外壳窗口（默认要求标题非空）；每项含 `ref/title/app/pid/focused/minimized`，对话框额外带 `"dialog": true`；不暴露 rect/hwnd。
- **`screenshot`**：返回 MCP image（base64）+ 文本 meta（`path/sha256/bytes/width/height/mime_type/format/window/ref?`），支持 `png`/`jpeg`；`annotate_tokens=true` 在 M1 返回 `invalid_argument`（M3）。
- **`app_launch`**：协议 URL 仅允许 `http/https/mailto`；exe 目标按 allow/deny 策略校验，`subprocess.Popen(list, shell=False)` 无 shell；新窗口等待超时返回 `ok: true, partial: true, timed_out: true, window: null`。
- **CLI 配置**：§15 中 `--token/--tokens-json` 属于 M2，当前未暴露（未实现的鉴权参数不提供，避免误解）；新增 `--allow-apps/--deny-apps`（逗号分隔）作为新会话默认应用策略；`--vision` 当前仅记录配置，`health` 的 `vision_mode` 仍显示 `off (M3)`。
- **架构**：新增 `src/desksnap/invoker.py`（短生命周期 helper 子进程，用于 Win32/WinForms 可能阻塞的 InvokePattern/Legacy 默认动作）；`scripts/fixture_winforms.ps1` 为真实冒烟使用的 WinForms 测试夹具；`scripts/_smoke_common.py` 为冒烟脚本共享工具。
- **冒烟退出码**：`0` 全部 PASS；`1` 存在 FAIL；`2` 无 FAIL 但存在 SKIP（例如无交互式桌面）；SKIP 项会明确打印原因，不视为通过。

### 18.1 第一层：无交互桌面降级 / 窗口消息输入（2026-12-15 增补）

- **输入路由**：新增 `--input-mode auto|message|sendinput`（环境变量 `DESKSNAP_INPUT_MODE`，默认 `auto`）。`auto`：交互式桌面用 `SendInput`，RDP 断开/锁屏（`OpenInputDesktop` 失败或前台为空）时自动改用窗口消息；`message`：始终使用窗口消息（不抢焦点，也可用于在交互桌面上验证降级路径）；`sendinput`：始终物理输入。`health`/`desktop_info` 返回 `input_mode` 与 `input_route`（`sendinput`/`message`）。
- **无交互桌面 / message 路径的行为**：
  - UIA Pattern（Invoke/Toggle/SelectionItem/ExpandCollapse/RangeValue/ScrollPattern/ValuePattern/Text）照常执行，不要求前台。
  - `window_focus` 不切换真实前台，返回 `ok: true, focused: false, partial: true, headless: true, hint`；不使旧 token 失效。
  - `click` 的鼠标兜底（无 Pattern/右击/双击）→ `via: "message"`：向控件 `NativeWindowHandle` 投递 `BM_CLICK`（按钮类）或 `WM_LBUTTON*/WM_RBUTTON*/WM_MBUTTON*`（客户区坐标）；无 HWND（WPF/UWP/自绘）返回 `not_actionable(reason="not_focusable")`。
  - `fill` 在 ValuePattern 不可用/失败时 → `via: "message"`（对 edit/document/combobox/spinner 等编辑控件发 `WM_SETTEXT`/`EM_REPLACESEL`，校验时回退 `WM_GETTEXT`）；无可用 HWND 返回 `not_actionable(reason="not_focusable")`。
  - `type`/`press` 在无交互桌面/message 路径必须提供 `ref`（`ref=None` 返回 `not_actionable(reason="not_focusable")`）；`type` 向可编辑 HWND 追加文本（`via: "message"`）；`press` 投递 `WM_KEYDOWN/WM_KEYUP`，对 edit/document 的 `Enter` 改为追加换行 `\r\n`（无真实焦点时投递 `VK_RETURN` 可能被窗口消息循环误判为默认按钮）；无 HWND 控件返回 `not_actionable(reason="not_focusable")`。
  - `scroll` 无 ScrollPattern → `via: "message"`（`WM_MOUSEWHEEL/WM_MOUSEHWHEEL`）；`hover` → `via: "message"`（`WM_MOUSEMOVE`，不保证触发悬停提示/菜单）；`click_at`（`--allow-coordinates` 时）用 `WindowFromPoint` 定位窗口后投递点击消息，`via: "message"`。
- **代际与观测**：无交互桌面下不因 `GetForegroundWindow` 返回 0/波动而递增 generation（窗口关闭/替换仍以存活检查触发 `stale_ref`）。settle 与动作后快照以动作前目标窗口为基线；交互桌面下前台切到新窗口时跟随新前台等待稳定；动作后快照优先取动作前窗口，仅当前台相对动作前发生变化时才跟随前台。
- **截图**：无交互桌面或屏幕捕获失败时退回 `PrintWindow` + `GetDIBits` 渲染窗口（WinForms/Win32 实测可用；被挂起的 UWP 窗口可能为空）。
- **已知边界（第一层不覆盖）**：UWP/WinUI 应用在断开的 RDP 会话下会被系统挂起（UIA 树为空），需要 console/虚拟显示会话保持 Active（第二层，本次未实现）；hover 提示/菜单、非标准 Win32 自绘控件、无 HWND 的 WPF 控件在无交互桌面下仍不可用。
- **冒烟**：`scripts/smoke_m0.py` / `scripts/smoke_m1.py` 在真实无交互桌面下自动走降级路径（只有计算器等 UWP 检查标记 SKIP 并退出码 2，其余照常断言）；支持 `--simulate-headless` 在交互桌面上通过替换 `desktop_interactive` 判定验证同一路径。
