# desksnap 启动开发提示词

把下面代码块中的内容作为新会话的第一条消息发给编码 agent（在 `F:\desksnap` 中工作）。

```text
你在 F:\desksnap 负责 desksnap 项目的首次落地开发。

开始前完整阅读：
1. F:\desksnap\docs\SPEC.md
2. F:\desksnap\AGENTS.md
3. F:\desksnap\README.md

项目核心：desksnap 是给 LLM 用的桌面自动化 MCP 服务。桌面 UI 由操作系统元组件构成，Windows UI Automation 暴露了角色/名称/状态/Pattern；我们把这些元组件映射成稳定 token（窗口 wN、元素 eN、视觉 vN），LLM 只选择 token，工具解析 token 后优先调用原生 Pattern，必要时才由工具内部计算坐标执行鼠标/键盘。LLM 不生成坐标，snapshot/query 不输出坐标；click_at 默认禁用。

可以借鉴 F:\selsnap 的语义快照、ref、动作观测和 MCP 服务结构思路，但必须注意：Web DOM/ARIA 与桌面可访问性树/UIA 平台不同，不能照搬其实现、默认值、线程模型、错误码语义或经验结论；必须根据 native 平台的具体问题具体分析，重要取舍写入 docs/decisions.md。

本轮目标：
- 先完成 SPEC 的 M0（只读 UIA 核心），验收全绿后再推进 M1（token 动作与观测闭环）。不要跳到 M3 视觉/OCR，也不要做跨平台。

硬性约束：
- 引用 F:\selsnap 只能借鉴设计思路；Web 与桌面平台不同，不能照搬本项目经验，遇到具体问题按 UIA/Windows 原生机制具体分析并记录 ADR。
- Windows-first，Python 3.11+；独立 .venv；包名 desksnap，入口 desksnap = "desksnap.server:main"，默认端口 8766。
- 所有快照/查询输出不含 rect/坐标；密码控件值脱敏；每个动作只接受 token 引用。
- UIA COM 调用在 session actor 线程内执行；鼠标/键盘输入与窗口聚焦经全局输入锁；不阻塞 MCP 事件循环。
- 默认安全：只读 session、应用 allow/deny、click_at 默认 policy_blocked、审计脱敏；不提供任意 shell。
- 注释少而精；面向调用的错误 message/hint 用中文；不硬编码机器路径/窗口标题/分辨率。
- 不修改 SPEC 的核心不变量；实现中必须做的取舍记录到 docs/decisions.md（ADR 格式，简短）。
- 不要 git commit/push，除非我明确要求。

建议实现顺序（M0）：
1. 做一个小 spike 确定 UIA 绑定方式（comtypes + CUIAutomation8 / pywinauto(backend="uia") / uiautomation），把选择与理由写入 docs/decisions.md，然后封装到 DesktopBackend 协议后；工具层只依赖协议。
2. 包骨架：pyproject.toml、config.py、errors.py、sessions.py（actor worker）、audit.py（基础脱敏）。
3. tokens.py：窗口 wN 注册、元素 eN 注册、RuntimeId+描述符解析、stale_ref 判定。
4. snapshot.py：UIA 树 walker/过滤/折叠/预算/文本渲染/诊断/stats（不输出坐标）。
5. Windows UIA backend：window_list、focus、get_tree、query、element_info、desktop_info、health。
6. MCP server：工具注册与返回结构；默认 session="default" 可省略；Streamable HTTP（mcp SDK，MCP 服务结构可借鉴 selsnap，但按桌面工具集重新设计）。
7. 测试：fake DesktopBackend 覆盖快照过滤/预算/渲染、token 分配与 stale、诊断、错误映射、只读与 click_at 策略。写 scripts/smoke_m0.py 在记事本、计算器上验证只读快照（无交互式桌面时明确跳过并说明原因）。

M0 验收：
- 记事本、计算器上 snapshot(mode="auto"|"uia") 返回带 [eN]/[wN] 的语义文本，interactive_count > 0，文本中无坐标/rect。
- desktop_info / window_list / window_focus / query / element_info / health / version 可用。
- 无窗口、最小化、无权限、无 UIA 节点等场景返回结构化 diagnostics。
- click_at 默认返回 policy_blocked；readonly 会话下动作类工具返回 forbidden。
- .venv\Scripts\python.exe -m pytest -q 全绿；scripts\smoke_m0.py 在可用桌面上通过。

M1 验收（M0 完成后继续）：
- 实现 click / fill / type / press / select / toggle / scroll / hover / form_state / app_launch / wait_for / dialog。
- click 先走 Pattern（Invoke/Toggle/SelectionItem/ExpandCollapse），失败才内部坐标点击，结果带 via；fill 先 ValuePattern.SetValue，失败键盘兜底，返回 value(脱敏)/value_len/verified/validation_message/form_error，校验不一致不硬报错。
- 动作后 settle（事件静默 + 树稳定 + 超时 partial）与 diff；stale_ref 附最新快照；窗口切换/大变化附完整快照。
- 仅用 token 在计算器上完成 1+2=3；记事本上 fill 文本并 verified=true；关闭窗口后旧 ref 返回 stale_ref；触发模态对话框返回 dialog_open（含 type/message/按钮 token）且 dialog 可 accept/dismiss。
- 写 scripts/smoke_m1.py 并运行；pytest 全绿。

交付与汇报：
- 代码、docs/decisions.md、scripts/smoke_m0.py、scripts/smoke_m1.py、测试；更新 README 的运行说明。
- 完成后汇报：工具列表、关键设计取舍、pytest 结果、真实冒烟结果（或跳过原因）、与 SPEC 的偏差、未决问题。
- 若 UIA 在本机不可用或某类应用拿不到树，不要伪造通过：给出真实诊断、已覆盖的应用范围和后续建议。
```

## 使用提示

- 若想分阶段推进，可以先只运行到 M0，验证后再单独开一轮只做 M1。
- 建议在交互式 Windows 桌面会话中运行真实冒烟；远程/无桌面会话下以 fake backend 单测为准。
- 开发过程中若出现与 SPEC 不同的重要决定（例如 UIA 绑定库、线程模型、模态检测策略），要求 agent 写入 `docs/decisions.md`，避免后续会话重复踩坑。
