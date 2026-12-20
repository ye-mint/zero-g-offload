# Zero-G Offload 自主委派与成本控制规则

> 本规则随 `zero-g-offload` 插件在全局所有对话中自动生效。Antigravity 主代理在收到任务时，先按以下规则自主决定是否将细化实现下沉给子代理执行，同时受插件 `config/settings.jsonc`、`config/policy.json` 与 `config/providers.json` 的硬策略控制。

## 1. 动态策略读取与自主判断原则

- 调度入口：`$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py`
- 统一配置文件：`$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/config/settings.jsonc`（同步 `policy.json`、`providers.json`、`pricing.json`）
- 收到需要编写代码、批量修改或调研仓库的任务时，主代理应参考当前 `policy` 中的策略强度（`intensity`：`conservative` / `balanced` / `aggressive` / `custom`）、委派模式（`delegation_mode`：`auto` 主代理自主判断 vs `threshold` 仅按阈值触发）与权限模式（`permission_mode`：`follow-primary` / `read-only` / `workspace-write` / `danger-full-access`）：
  - **应当自主委派子代理**（当 `enabled: true` 且处于 `delegation_mode: "auto"` / `allow_auto_delegate: true` 时由主代理自主评估上下文与复杂度；处于 `delegation_mode: "threshold"` 时严格按以下阈值触发）：
    1. **上下文负载触发**：当 `context_load_threshold_pct > 0`（均衡默认 `60%`）且主代理估算当前对话上下文负载已达到或超过该百分比时，应主动将代码检索、批量改造、长输出编写与测试排错下沉给子代理，防止主上下文膨胀截断；
    2. **工作量触发**：预计新增/修改代码行数达到或超过 `min_lines_threshold`（均衡默认 `80` 行），或涉及文件数达到 `min_files_threshold`（均衡默认 `2` 个）；
    3. **多轮迭代触发**：需要多轮测试、编译、排错迭代（预计工具调用步数 ≥ `min_steps_threshold`，均衡默认 `4` 步）；
    4. **只读调研触发**：需要对较大目录做只读代码调研与结构总结（使用 `--role researcher`）。
  - **禁止委派子代理（必须由主代理直接完成）**：
    1. 纯问答、方案讨论、代码评审、单文件极小改动（≤ 20 行或 1–2 处局部修改，且上下文负载低于 `context_load_threshold_pct`）；
    2. 涉及敏感凭据（`.env` / `.credentials.yaml` / API Key）、不可逆系统操作或跨工作区规则维护；
    3. `policy` 中 `enabled: false`，或今日消耗已达 `daily_limit_mode` 对应上限（`daily_cost_limit_cny` / `daily_token_limit`）或 `daily_call_limit`；当处于 `delegation_mode: "threshold"`（即 `allow_auto_delegate: false`）时，仅在任务达到阈值条件后委派；
    4. 用户明确要求“不要用子代理”或“由你亲自处理”。

## 2. 委派规范与验收铁律

1. **分片粒度与并发派发**：禁止把数十个文件的大工程塞进单次长子代理调用。大型迁移/重构应按模块分片（**建议每单聚焦 3–5 个核心文件 / ≤ 15 步**）；互不冲突的只读调研或独立模块可通过 `batch --spec <batch.json> --max-workers N` 并发启动多个子代理（默认拦截同目录并发写入碰撞），派发前可加 `--dry-run` 预检。
2. 首次派发优先编写精简任务构想书（`--task-file`）并绑定 `--task-name`，后续返工或扩展一律使用 `resume --task-name` 续接。对超长输出务必使用 `--save-message-to <path.md>` 与 `--output-file <res.json>`（UTF-8 原生直写，避免 PowerShell `>` 生成 UTF-16 或正文被截断）；需要监控进度时可加 `--progress`。
3. 默认使用 `providers.json` 中当前激活的供应商（或已配置的按角色路由 `role_providers`，默认 `deepseek-harness`），也可按任务需要通过 `--provider` 指定其他模型 API（含内置沙箱工具循环的 OpenAI 兼容 API / Ollama）或外部 Agent CLI。首次派发支持 `--fallback-provider`（或配置 `fallback_provider`）在主服务不可用/限流时自动故障转移。
4. 默认保持 `workspace-write`（调研用 `researcher` 的 `read-only`——plugin 已强制隔离只读目录，不会在只读源仓写入 `.zero-g-state.json`）；若在 `Z:\` 等挂载盘遇到 `SetNamedSecurityInfoW` Windows ACL 阻断导致无法运行自测命令，再显式传入 `--mode danger-full-access`（仅当 `allowed_modes` 允许时）。
5. 子代理返回后，**主代理必须亲自运行核心测试或关键命令进行最终验收**，不得仅凭子代理汇报结案。
6. **分级熔断与接管铁律**：一旦 CLI / ACP 返回 `primary_agent_tip` 或触发报错，**严禁对原超限任务死循环重试或空转等待**，应按 `recovery_scope` 区分处理：
   - **`recovery_scope: "session"`**（如 `POLICY_DISABLED`、`POLICY_DAILY_LIMIT_EXCEEDED`、`SUBAGENT_UNREACHABLE`、`MISSING_CREDENTIAL`）：**本会话全局停用子代理**，立即由主代理接管全部剩余工作并向用户说明触发的 `limit_type` 与 `error_message`；
   - **`recovery_scope: "task"`**（如 `SUBAGENT_IDLE_TIMEOUT`、`SUBAGENT_TIMEOUT`、`POLICY_MAX_TURNS_EXCEEDED`）：**单任务局部超时/超轮**——先查看实时 `.jsonl` 日志与已落盘文件；若已保存 `session_id`，可拆小粒度后用 `resume` 续接或仅由主代理接管该超时子任务，**不阻断后续其他独立模块继续分片委派子代理**。
7. 严禁在任务单、参数、日志摘要或回复中输出任何 API Key 明文。
8. 当用户要求“打开监控面板 / 管理 API / 调整策略强度 / 查看花费与 Token 消耗”时，优先调用 MCP 工具 `open_dashboard` 打开面板；若只需轻量查询状态或配额摘要，可直接调用 `get_offload_status` 或 `get_usage_summary`。

## 3. 用户即时覆盖权

- 用户明确说“用子代理 / DS 做”或“别用子代理，你直接做”时，无条件服从用户当次要求（但仍受 `enabled: false` 与每日硬熔断上限约束）。
