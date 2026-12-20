# Changelog / 更新日志

All notable feature updates and release highlights for **AGY Zero-G Offload** are documented here.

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
