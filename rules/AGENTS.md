# Zero-G Offload 自主委派与成本控制规则

> 本规则随 `zero-g-offload` 插件在全局所有对话中自动生效。Antigravity 主代理在收到任务时，先按以下规则自主决定是否将细化实现下沉给子代理执行，同时受插件 `config/settings.jsonc`、`config/policy.json` 与 `config/providers.json` 的硬策略控制。

## 1. 动态策略读取与自主判断原则

- 调度入口：`$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py`
- 统一配置文件：`$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/config/settings.jsonc`（同步 `policy.json`、`providers.json`、`pricing.json`）
- 收到需要编写代码、批量修改或调研仓库的任务时，主代理应参考当前 `policy` 中的策略强度（`intensity`：`conservative` / `balanced` / `aggressive` / `custom`）及对应阈值：
  - **应当自主委派子代理**（当 `enabled: true` 且 `allow_auto_delegate: true`）：
    1. **上下文负载触发**：当 `context_load_threshold_pct > 0`（均衡默认 `60%`）且主代理估算当前对话上下文负载已达到或超过该百分比时，应主动将代码检索、批量改造、长输出编写与测试排错下沉给子代理，防止主上下文膨胀截断；
    2. **工作量触发**：预计新增/修改代码行数达到或超过 `min_lines_threshold`（均衡默认 `80` 行），或涉及文件数达到 `min_files_threshold`（均衡默认 `2` 个）；
    3. **多轮迭代触发**：需要多轮测试、编译、排错迭代（预计工具调用步数 ≥ `min_steps_threshold`，均衡默认 `4` 步）；
    4. **只读调研触发**：需要对较大目录做只读代码调研与结构总结（使用 `--role researcher`）。
  - **禁止委派子代理（必须由主代理直接完成）**：
    1. 纯问答、方案讨论、代码评审、单文件极小改动（≤ 20 行或 1–2 处局部修改，且上下文负载低于 `context_load_threshold_pct`）；
    2. 涉及敏感凭据（`.env` / `.credentials.yaml` / API Key）、不可逆系统操作或跨工作区规则维护；
    3. `policy` 中 `enabled: false`、`allow_auto_delegate: false`，或今日消耗已达 `daily_limit_mode` 对应上限（`daily_cost_limit_cny` / `daily_token_limit`）或 `daily_call_limit`；
    4. 用户明确要求“不要用子代理”或“由你亲自处理”。

## 2. 委派规范与验收铁律

1. 首次派发优先编写精简任务构想书（`--task-file`）并绑定 `--task-name`，后续返工或扩展一律使用 `resume --task-name` 续接。
2. 默认使用 `providers.json` 中当前激活的供应商（默认 `deepseek-harness`），也可按任务需要通过 `--provider` 指定其他模型 API 或外部 Agent CLI。
3. 默认保持 `workspace-write`（调研用 `researcher` 的 `read-only`）；若在 `Z:\` 等挂载盘遇到 `SetNamedSecurityInfoW` Windows ACL 阻断导致无法运行自测命令，再显式传入 `--mode danger-full-access`（仅当 `allowed_modes` 允许时）。
4. 子代理返回后，**主代理必须亲自运行核心测试或关键命令进行最终验收**，不得仅凭子代理汇报结案。
5. 严禁在任务单、参数、日志摘要或回复中输出任何 API Key 明文。
6. 当用户要求“打开监控面板 / 管理 API / 调整策略强度 / 查看花费与 Token 消耗”时，优先调用 MCP 工具 `open_dashboard` 打开面板。

## 3. 用户即时覆盖权

- 用户明确说“用子代理 / DS 做”或“别用子代理，你直接做”时，无条件服从用户当次要求（但仍受 `enabled: false` 与每日硬熔断上限约束）。
