# Changelog / 更新日志

All notable feature updates and release highlights for **AGY Zero-G Offload** are documented here.

---

## [v3.4.4c] - 2026-12-29

### 2026-12-31 · 完整兼容包 / Compatibility ZIP

在同一发行页下载 `zero-g-offload-v3.4.4c-compat.zip`，可直接安装。原标签、`-plugin.zip` 和校验值保持不变。

- **反重力**的 Windows 和 macOS/Linux 安装脚本复用同一套文件清单。升级保留已有的 `.env`、`config/` 和 `data/`，新安装为 `monitor` 记录 Python 解释器路径。
- **通用 MCP 与 ACP** 新增 `--host mcp`、`--host zed`、`--host jetbrains` 和 `--config-only`。面板按客户端展示配置，复制时排除 CLI 示例。
- **ACP v1** 在结束当前轮次前发送 `session/update` 正文，修复客户端看不到回复的问题。支持跨进程 `session/resume`，不回放历史。原有字符串请求仍可读取 `result.output`。Python 子进程使用 UTF-8 读写管道。

The complete `-compat.zip` installs on its own. The original tag, `-plugin.zip` and checksum are unchanged.

- **Antigravity** installers use the same file list, keep existing credentials, configuration and data, and bind new installations to the selected Python interpreter.
- **MCP and ACP** users can export client settings with `--config-only` and dedicated targets for generic MCP, Zed and JetBrains. The dashboard copies configuration separately from the CLI example.
- **ACP v1** sends the reply through `session/update` before the turn ends. Clients can use `session/resume` across processes without history replay. Legacy string prompts retain `result.output`. Python child processes exchange UTF-8 over their pipes.

### 原版 / Original package

自 v3.4.4c 起，项目的代码优化助手由 Google Gemini 更换为 OpenAI Codex。

- 在现有安装目录运行 `python scripts/install_codex.py`，即可为 **Codex** 注册本地插件、技能和 MCP 服务。用 `--check` 核对注册结果。Codex 与 Antigravity 共用配置和用量记录。
- **ACP** 在命令行子进程运行或 HTTP 等待响应时可以处理 `session/cancel`。取消和超时分开记录，同一会话可继续派单。
- **控制面板和预检** 复用未变的统计结果，减少重复查找 `dsh` 和解析配置的开销。服务商、对话明细和总计使用相同的时间范围。
- **自动汇率刷新** 将结果写入 `data/exchange_rate.json`，保留手动定价。离线时沿用上一条可用汇率或配置的回退值。

Starting with v3.4.4c, OpenAI Codex takes over from Google Gemini as the project's code optimization assistant.

- Run `python scripts/install_codex.py` in the existing installation to register the local **Codex plugin**. Use `--check` to verify the plugin and its MCP entry. Antigravity and Codex share the same configuration and usage ledger.
- **ACP** accepts `session/cancel` while a CLI process runs or an established HTTP request waits for a response. The next turn can reuse the session. Timeouts and cancellations have separate outcomes.
- **Dashboard and preflight checks** reuse unchanged summaries and reduce repeated binary lookups and configuration parsing. Provider and conversation totals respect the requested period.
- **Automatic FX updates** use `data/exchange_rate.json` and preserve manual catalog edits. Offline refreshes use a previous quote or the configured fallback.

---

## [v3.4.1] - 2026-12-20

### 问题修复与兼容性加固 / Bug Fixes & Compatibility

- **兼容 MCP Python SDK `1.x` 与 `2.x`（Dual MCP SDK Compatibility）**：适配上游 `mcp 2.x` 将 `FastMCP` 重命名为 `MCPServer` 及 `CallToolResult` 字段下划线化的破坏性变更，新老 Python 环境均可直接运行；CI 矩阵新增 `1.x` + `2.x` 双版本自动化校验。
- **修复 ACP 服务端 Windows 非 UTF-8 管道崩溃与会话角色丢失**：为 `acp_server/server.py` 的 `stdin` / `stdout` 强制启用 UTF-8 流重配，修复在默认 `cp936` / `cp1252` 管道下收发中文与特殊符号时的 `UnicodeEncodeError`；同时修复 `session/prompt` 未继承 `session/new` 设定的 `role` 与 `mode` 的问题。
- **修复思考模型（`deepseek-reasoner` / Kimi）多步工具调用 `HTTP 400`**：在单轮 HTTP 工具循环内原样回传 `assistant` 消息中的 `reasoning_content`，并在跨轮落盘时自动剥离。
- **修复前端 API 弹窗单价误固化与币种覆盖**：仅当用户实际修改单价输入框时才写入自定义单价，避免将 `_default` 兜底价或本地免费 Ollama 模型误固化至 `pricing.json`，同时保留模型原有 `CNY` / `USD` 计价币种。
- **沙箱符号链接复核与只读日志目录统一**：`grep_search` 对扫描到的子文件统一经 `resolve_path` 复核真实目标路径，防止通过文件符号链接越界读取工作区外文件或 `.env`；统一 `DSH_READONLY_LOGS_DIR` 在 CLI 与 HTTP 会话恢复中的路径解析。

---

## [v3.4.0] - 2026-12-20

### 核心功能更新 / Feature Updates

- **HTTP / Ollama 内置沙箱工具循环与多轮会话（Built-in Sandboxed Tool Loop & Stateful Sessions）**
  - 无需额外安装第三方 Agent CLI，任意 OpenAI 兼容 API（DeepSeek、OpenAI、Groq、硅基流动、OpenRouter 等）与本地 Ollama 模型均可直接执行多步代码调研、文件读写与测试命令。
  - 按权限模式严格隔离工具集：`read-only` 仅开放 `list_dir` / `read_file` / `grep_search`；`workspace-write` 与 `danger-full-access` 额外开放 `write_file` / `replace_in_file` / `run_command`，全模式拦截路径穿越与 `.env` 敏感文件读取。
  - 支持 HTTP 会话上下文落盘续接（`resume`），并对不支持 `tools` 或要求 `max_completion_tokens` 的模型自动降级重试。
- **按角色路由与自动故障转移（Per-Role Model Routing & Failover Provider）**
  - 支持为 `coder`（编码）、`researcher`（调研）、`tester`（测试）分别绑定不同服务商（例如用本地免费 Ollama 做只读调研、高智商 API 做复杂重构）。
  - 支持指定 `★ 故障备选（Fallback）` 服务商，当主服务商触发限流（429）、服务端异常（5xx）或连接超时时自动无感切换兜底。
- **控制面板全面升级（Control Panel Upgrades）**
  - **模型管理**：新增三角色路由快捷下拉栏、服务商卡片就绪状态指示灯、单服务商调用次数/费用徽章、`★ 故障备选` 一键开关，以及 API 弹窗内的模型自定义单价编辑（输入 / 缓存命中 / 输出）。
  - **明细与诊断**：逐次调用明细新增 `.jsonl` 原始运行日志一键打开、错误码与故障转移标记；设置弹窗新增「实时连通性探测」与「同步在线模型价格」快捷按钮。
- **无头 CLI 运维、ACP 会话持久化与批量实时熔断（Headless CLI Ops, Persistent ACP & Live Batch Breakers）**
  - CLI 新增 `gc` 历史日志清理、`doctor --live` 真实低开销连通性探测，以及 `providers` / `policy` / `pricing` 命令行直接改配能力。
  - ACP 服务端新增会话落盘持久化（`loadSession` / `session/load`）、运行中取消（`session/cancel`）以及 `zero_g/providers`、`zero_g/preflight` 扩展方法。
  - `batch` 并发派单新增运行期实时累计费用与有效 Token 硬熔断，超限后立即中止排队子任务并回传明确 `limit_type`。
- **开箱即用插件发行包打包器（Prebuilt Plugin Bundle Packager）**
  - 新增 [`scripts/package_plugin.py`](scripts/package_plugin.py)，一键构建内含预编译 `ui/dist/dashboard.html` 的纯净插件压缩包（终端用户无需安装 Node.js / npm，自动剔除 `.env` 与本地缓存并输出 SHA-256 校验值）。

### 优化与修复简述 / Improvements & Fixes

- 增量文件缓存加速 `usage_history.jsonl` 读取与面板刷新；自动补齐 18 款主流模型默认单价而不覆盖用户自定义配置。
- 自动在 `.zero-g-logs/` 生成 `.gitignore` 防止运行日志误入版本库；扩展调试日志密钥遮罩规则（`sk-ant-` / `gsk_` / `xai-`）与跨进程文件锁保护。
- 新增 Ubuntu / Windows / macOS 三平台 GitHub Actions 自动化编译、单测与打包校验流水线。

---

## [v3.3.0] - 2026-12-06

### 核心功能更新 / Feature Updates

- **分级恢复引导与批量并发调度（Scoped Recovery & Batch Dispatch）**：区分会话级熔断（`recovery_scope: "session"`）与单任务局部超时（`recovery_scope: "task"`）；新增 `batch` 多子代理并发执行与同目录并发写入冲突拦截。
- **全能安装引导与主流预设扩充（AI-Ready Setup & 15 Vendor Presets）**：新增 `AGENT.md` AI 自助安装手册、`export-mcp-config` 多宿主配置导出；内置服务商预设扩充至 15 家，完整支持本地 Ollama 零成本核算与免 Key 校验。
- **只读工作区零污染隔离（Read-Only Workspace Isolation）**：`read-only` 调研任务日志与状态自动分流至插件隔离目录，不在目标源码仓留下任何临时文件。

### 优化与修复简述 / Improvements & Fixes

- 完善跨进程原子写入与状态锁、日志轮转（`2 MB × 3`）、在线汇率与模型价格同步机制，以及插件名称统一升级为 **AGY Zero-G Offload · Subagent Router**。

---

## [v3.2.0] - 2026-12-03

### 核心功能更新 / Feature Updates

- **策略引擎与多维度熔断器（Policy Presets & Circuit Breakers）**：重构保守 / 均衡 / 激进三档预设额度；拆分「主代理自主判断委派」与「自定义阈值委派」二选一模式；新增单次调用总时长、无输出空闲超时与连接失败快速熔断提示（`primary_agent_tip`）。
- **双语文档与一键装卸脚本（Bilingual Docs & Install/Uninstall Scripts）**：新增中英双语可切换 `README`、面板预览截图，以及跨平台 `install` / `uninstall` 脚本。

### 优化与修复简述 / Improvements & Fixes

- 统一 `zero-g-offload` 命名空间与 `/` 跨平台路径分隔符；修复策略切换提示等多语言（`zh-CN` / `zh-TW` / `en-US`）本地化细节。
