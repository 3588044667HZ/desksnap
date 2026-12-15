# desksnap — Agent 开发指南

本文件约束在 `F:\desksnap` 中进行开发的所有 AI/人类协作者。

## 开始之前

按顺序阅读：

1. `docs/SPEC.md`（唯一行为基线）
2. `docs/KICKOFF_PROMPT.md`（当前阶段任务）
3. `README.md`

若文档与代码冲突，以 `docs/SPEC.md` 为准，并在完成时同步文档。

## 参考 selsnap 的边界

允许引用 `F:\selsnap` 的设计经验，但 Web DOM/ARIA 与桌面可访问性树/UIA 平台不同，**不能照搬**：不要直接复制其实现、默认值、错误码语义或性能假设。线程模型、Pattern 可用性、焦点/前台、权限（UIPI）、事件、窗口生命周期、输入法等必须按桌面原生问题具体分析；重要取舍写入 `docs/decisions.md`。

## 不可违反的核心不变量

1. **LLM 只选择 token，不生成坐标。** 快照/查询返回 `eN`、`wN`、`vN`；动作只接受 token。`snapshot`/`query` 输出中不得包含 rect/坐标。`click_at` 默认禁用，仅在 `--allow-coordinates` 时可用。
2. **元组件优先。** `click` 先走 UIA Pattern（Invoke/Toggle/SelectionItem/ExpandCollapse 等）；`fill` 先走 `ValuePattern.SetValue`。鼠标/键盘只是工具内部兜底，坐标由工具从元素自身计算。
3. **快照是裁剪后的文本。** 只输出有交互能力或有内容价值的节点，角色+名称+关键状态；有节点/字符预算；结果带 `mode`、`stats`、`interactive_count`。
4. **动作自带观测。** 每个动作后 settle + diff；引用/窗口失效返回 `stale_ref` 并附带最新快照；窗口切换或变化过大返回完整快照。
5. **超时尽量给部分状态。** 启动/聚焦/等待/稳定超时返回 `partial: true` + 当前可用状态，不硬失败（除真正的参数/策略/目标不存在错误）。
6. **密码与敏感输入脱敏。** `IsPassword` 控件在快照、`fill` 返回值、`form_state`、审计日志中一律 `•••`；`fill`/`type` 的文本审计只记长度与摘要。
7. **桌面是全局资源。** 所有鼠标/键盘输入与窗口聚焦经全局 `input_lock`；每个 session 的 UIA COM 调用在其 actor worker 线程内执行，不阻塞 MCP 事件循环。
8. **安全默认。** 只读会话、应用 allow/deny、高危动作确认、`click_at` 关闭、不提供任意 shell。任何绕过这些默认值的改动都需要在 `docs/decisions.md` 记录理由。

## 环境与命令

- Windows 10/11，Python 3.11+。
- 在项目根创建并使用独立 venv：

```powershell
E:\python311\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
```

- 测试：

```powershell
.venv\Scripts\python.exe -m pytest -q
```

- 真实应用冒烟（需要交互式桌面）：

```powershell
.venv\Scripts\python.exe scripts\smoke_m0.py
.venv\Scripts\python.exe scripts\smoke_m1.py
```

- 启动 MCP 服务（默认端口 8766，避免与 selsnap 的 8765 冲突）：

```powershell
.venv\Scripts\desksnap.exe --port 8766
```

## 代码约定

- Python 3.11，`from __future__ import annotations`，完整类型标注，模块小而清晰。
- 面向调用方的 `message`/`hint` 用中文；标识符、工具名、角色名用英文。
- 注释少而精，只在非显然的约束（COM 线程、DPI、输入法、UIA 事件）处写。
- 错误统一用 `ToolError(code, message, hint=..., details=...)` 并转成 `{ok: false, error: {...}}`。
- 工具注册、鉴权、审计、会话 actor 可以借鉴 `F:\selsnap\src\selsnap` 的结构；但只借鉴设计模式，不能照搬 Web 相关逻辑或默认值，需按桌面原生问题具体分析。
- 不硬编码机器路径、端口、窗口标题；测试不依赖固定分辨率/窗口位置。

## 测试与交付规则

- 每个新行为至少有一个单元测试；UIA 相关逻辑用 fake `DesktopBackend` 驱动，保证无桌面环境也能 `pytest` 全绿。
- 真实 Windows 冒烟脚本用于验证 UIA 后端；无法运行（无交互式桌面）时明确输出跳过原因，不能假装通过。
- 完成一个阶段后：更新 `README.md` 的运行说明；行为变化同步 `docs/SPEC.md`；重要取舍写入 `docs/decisions.md`。
- 不要提交 `.venv/`、`var/`、`*.egg-info/`、缓存、截图产物或本地 IDE 配置。
- 除非用户明确要求，否则不要 `git commit` / `git push`。
- 最终汇报：实现了什么、如何验证、测试结果、与 SPEC 的偏差、未决问题。
