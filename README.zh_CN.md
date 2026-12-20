[English](README.md) | **简体中文**

# AGY Zero-G Offload · Subagent Router

**替你的主代理卸载繁重编码负担。**  
Zero-G Offload 是一款由规则与策略驱动的子代理卸载引擎、上下文负载控制器、双币种成本核算工具与交互式 MCP App 控制面板，兼容 **Antigravity**、**Claude Code**、**OpenAI Codex**、**Zed / JetBrains（ACP）**、**DeepSeek Harness**、**WorkBuddy** 与本地 CLI 工作流。

[![Release](https://img.shields.io/badge/Release-v3.4.1-6366f1)](https://github.com/ye-mint/zero-g-offload/releases)
[![Protocols](https://img.shields.io/badge/Protocols-MCP%20%7C%20ACP%20%7C%20CLI-3b82f6)](#多生态协议兼容)
[![UI Languages](https://img.shields.io/badge/i18n-zh--CN%20%7C%20zh--TW%20%7C%20en--US-10b981)](#交互式控制面板)
[![Changelog](https://img.shields.io/badge/文档-更新日志-0ea5e9)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-amber.svg)](LICENSE)

<p align="center">
  <img src="assets/dashboard-overview.png" alt="Zero-G Offload 控制面板总览" width="880" />
  <br />
  <sub><b>图 1：</b>统一控制面板 —— 实时费用/额度 KPI 卡、活动热力图、对话消耗统计、模型管理与三档策略预设。</sub>
</p>

<p align="center">
  <img src="assets/custom-policy-modal.png" alt="Zero-G Offload 自定义策略配置弹窗" width="520" />
  <br />
  <sub><b>图 2：</b>自定义策略配置 —— 「允许主代理自主判断 / 自定义阈值委派」互斥切换、超时与空闲熔断设置，以及四选一权限控制。</sub>
</p>

---

## 它解决什么问题（为何是主动路由，而非强行劫持）

主代理在执行大型目录调研、多文件批量重构或多轮编译/测试排错时，极易把高成本主上下文与输出额度耗尽；但另一方面，**不分青红皂白把每一句对话都劫持到子代理**，反而会破坏交互体验并拖慢简单问答的响应速度。

Zero-G Offload 采用**主代理自主判断 + 策略硬熔断**的协同路由机制：

1. **规则驱动的主动下沉**：主代理根据 [`config/settings.jsonc`](config/settings.jsonc) 与 [`rules/AGENTS.md`](rules/AGENTS.md) 主动判断是否派单。简单问答、方案讨论与极小改动由主代理直接完成；高上下文负载、批量文件改造与多轮测试迭代自动下沉给子代理。
2. **上下文隔离与省 Token**：子代理的过程输出与迭代日志隔离保存在 `.zero-g-state.json` 与 `.zero-g-logs/` 中，只向主代理回传精炼的结构化 JSON 摘要。
3. **单模式预算熔断**：通过 `daily_limit_mode`（`"cost"` 按金额 或 `"tokens"` 按用量）与单任务最大续接轮数限制，防止异常循环造成预算失控。

| 能力对比 | 普通 MCP 包装器 | 单家 Agent CLI | 纯统计监控面板 | **Zero-G Offload** |
| :--- | :---: | :---: | :---: | :---: |
| **多协议宿主支持（MCP + ACP + CLI）** | 仅 MCP | 仅 CLI | 仅本地日志 | **支持 MCP App + ACP stdio + CLI** |
| **上下文负载触发阈值（`context_load_threshold_pct`）** | 无 | 无 | 无 | **支持（规则 + 策略协同）** |
| **15 家已校验服务商预设 + 自定义 API / CLI** | 手写 JSON | 绑定单一模型 | 不适用 | **图形化管理 + `.env` 密钥隔离** |
| **在线汇率（默认 `6.7` 回退）+ 限额自动换算** | 无 | 无 | 部分支持 | **支持（严格单模式熔断）** |
| **密钥脱敏与零泄露诊断（`DEBUG` 日志）** | 少见 | 视实现而定 | 不适用 | **严格 `.env` 隔离 + 日志自动遮罩** |

---

## 快速开始（最小闭环）

在仓库根目录依次执行以下 3 步即可跑通闭环：

### 1. 一键安装（发行版压缩包 / 脚本 / AI 自动安装）

**方式 A —— 下载预构建插件压缩包（无需 Git 与 Node.js）：**
前往 [**GitHub Releases**](https://github.com/ye-mint/zero-g-offload/releases/latest) 下载 `zero-g-offload-v3.4.1-plugin.zip`，将其中的 `zero-g-offload/` 解压至 `%USERPROFILE%\.gemini\config\plugins\`（Windows）或 `~/.gemini/config/plugins/`（macOS / Linux），随后运行一次目录内的 `install.ps1` 或 `install.sh` 即可自动校验 Python `mcp` 依赖并生成 `.env`。

**方式 B —— Windows（PowerShell 克隆安装）：**
```powershell
git clone https://github.com/ye-mint/zero-g-offload.git
cd zero-g-offload
powershell -ExecutionPolicy Bypass -File ./install.ps1
```

**macOS / Linux（Bash）：**
```bash
git clone https://github.com/ye-mint/zero-g-offload.git
cd zero-g-offload
chmod +x ./install.sh && ./install.sh
```

> **新手提示**：你也可以直接让 Antigravity、Claude Code、Codex 或 Cursor 阅读 [`AGENT.md`](AGENT.md) 并回复：*“请阅读 `AGENT.md` 并帮我安装配置 Zero-G Offload。”*

### 2. 配置 `.env` 密钥与 `config/settings.jsonc`

在安装目录（默认 `$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/.env`）填入对应服务商密钥（字段模板见 [`.env.example`](.env.example)）：

```env
DEEPSEEK_API_KEY=sk-your-key-here
```

如需在插件未运行时修改默认语言（`zh-CN` / `zh-TW` / `en-US`）、上下文负载阈值或限额模式，可直接编辑带英文注释的 [`config/settings.jsonc`](config/settings.jsonc)。

### 3. 运行自检与首个下沉任务

```powershell
# 1) 检查当前激活模型、.env 密钥就绪状态与策略限制
python scripts/zero_g_offload.py doctor

# 2) 运行一个只读调研示例，验证子代理调用与计费流水闭环
python scripts/zero_g_offload.py run --workdir . --role researcher --task "Summarize this repository structure in 3 bullets"

# 3) 查看累计 Token 消耗与双币种费用统计
python scripts/zero_g_offload.py usage

# 4) 零消耗预检（--dry-run）、并发批处理、日志导入与过期日志清理（gc）
python scripts/zero_g_offload.py run --workdir . --role researcher --task "Summarize repo" --dry-run
python scripts/zero_g_offload.py batch --spec batch.json --max-workers 3 --progress --fallback-provider ollama
python scripts/zero_g_offload.py import-logs --logs-dir .zero-g-logs
python scripts/zero_g_offload.py gc --workdir . --max-age-days 30 --dry-run
```

在支持 MCP App 的宿主（如 Antigravity）中调用 `open_dashboard` 或从插件栏打开 **Zero-G Offload**，即可进入图形控制面板；也可直接调用轻量 MCP 工具 `get_offload_status` 与 `get_usage_summary` 获取精简状态与统计摘要。OpenAI 兼容接口（含 Ollama）现已内置**带缓存友好 `system` 提示词的有状态多轮会话**（`run` + `resume`）及**受沙箱权限约束的工具循环**（`read-only` 开放 `list_dir`/`read_file`/`grep_search`；可写模式另开放 `write_file`/`replace_in_file`/`run_command`，不支持工具调用的端点自动回退纯对话），并支持非续接自动故障转移（`fallback_provider`）与**按角色独立路由**（`role_providers` / `providers --bind-role`）。

无图形面板的纯 CLI / SSH 环境也可直接管理路由、策略与模型单价：

```powershell
python scripts/zero_g_offload.py providers --activate deepseek-harness --set-fallback ollama --bind-role researcher=ollama
python scripts/zero_g_offload.py policy --preset balanced --limit-mode cost --daily-cost 50
python scripts/zero_g_offload.py pricing --set-model my-custom-model --input-price 0.5 --output-price 2.0 --currency USD
```

---

## 策略与配置说明

### 哪些任务适合下沉？

| 建议下沉子代理（`run` / `resume`） | 保留在主代理直接处理 |
| :--- | :--- |
| 当前对话上下文负载达到 **`context_load_threshold_pct`**（默认 `60%`） | 纯问答、架构探讨或代码评审 |
| 预计修改代码行数 `>= min_lines_threshold`（`80`）或文件数 `>= min_files_threshold`（`2`） | 上下文较轻时的单文件极小改动（`<= 20` 行） |
| 需要多轮编译 / 测试 / 排错迭代（`>= min_steps_threshold`，默认 `4` 步） | 涉及 `.env` 敏感凭据或跨工作区全局规则变更 |
| 大目录只读代码检索与结构总结（`--role researcher`） | 用户明确要求“亲自处理 / 不要用子代理” |

### `config/settings.jsonc` 关键配置项

- **`ui.language`**：界面语言，可选 `"zh-CN"` / `"zh-TW"` / `"en-US"`
- **`ui.display_currency`**：默认显示币种 `"CNY"` / `"USD"`（也可在面板顶部第 1 格右上角单击胶囊切换）
- **`ui.show_call_details`**：是否显示单次调用明细表（默认 `false`，减少响应体缓存占用）
- **`ui.debug_mode`**：是否输出诊断日志到 `data/debug.log`（默认 `false`，开启后会自动对密钥脱敏）
- **`policy.enabled`**：插件总开关（`true` / `false`）
- **`policy.context_load_threshold_pct`**：主代理上下文负载触发百分比（`0`–`100`，均衡档默认 `60`，设为 `0` 关闭）
- **`policy.daily_limit_mode`**：每日限额生效模式（`"cost"` 按金额 或 `"tokens"` 按用量）；在自定义策略弹窗切换模式时，会自动按当前模型定价换算对应上限
- **`policy.allowed_modes`**：允许子代理使用的沙箱权限模式（`"read-only"`、`"workspace-write"`、`"danger-full-access"`）

---

## 架构设计

```mermaid
flowchart LR
    Host["主代理宿主<br/>(Antigravity / Claude Code / Codex / Zed ACP)"]
    Rules["策略与上下文负载规则<br/>(config/settings.jsonc + rules/AGENTS.md)"]
    MCP["MCP App 服务<br/>(mcp_server/server.py)"]
    ACP["ACP JSON-RPC 2.0 服务<br/>(acp_server/server.py)"]
    CLI["统一 CLI 入口<br/>(scripts/zero_g_offload.py)"]
    Adapters["标准适配器注册表<br/>(dsh | openai_compat | claude_code | codex_cli | generic_cli)"]
    Pricing["实时汇率与计价遥测<br/>(zero_g_offload/pricing.py + data/usage_history.jsonl)"]

    Host --> Rules
    Host -->|MCP / UI| MCP
    Host -->|ACP stdio| ACP
    Host -->|Subprocess JSON| CLI
    MCP --> Pricing
    ACP --> Adapters
    CLI --> Adapters
    Adapters --> Pricing
```

## 多生态协议兼容

| 宿主 / 生态 | 接入方式 | 配置说明 |
| :--- | :--- | :--- |
| **Antigravity** | 内置 MCP 插件（`mcp_config.json`） | 安装至 `$env:USERPROFILE/.gemini/config/plugins/zero-g-offload` 后自动挂载为 `zero-g-offload_monitor` |
| **Claude Code** | MCP（`stdio`） | 将 `mcp_server/server.py` 配置填入 `.mcp.json` 或 `~/.claude.json` |
| **OpenAI Codex** | MCP（`stdio`） | 将 `[mcp_servers.zero_g_offload]` 写入 `~/.codex/config.toml` |
| **Zed / JetBrains / ACP 宿主** | ACP（`JSON-RPC 2.0 stdio`） | 将 `agent_servers` 指向 `acp_server/server.py`（支持 `session/load`、`session/cancel`、`zero_g/providers`、`zero_g/preflight`） |
| **DeepSeek Harness / WorkBuddy / 脚本** | 统一 CLI（`JSON stdout`） | 直接调用 `python scripts/zero_g_offload.py ...` |

随时生成各客户端可直接粘贴的配置片段：

```powershell
python scripts/zero_g_offload.py export-mcp-config --host all
```

---

## 交互式控制面板

- **顶部 4 格对齐指标卡**：今日费用/用量（右上角集成 `CNY` / `USD` 单击切换按钮）、当前状态与激活模型（未配置时显示 `未配置 API`）、剩余设定额度（随当前生效限额模式动态计算）、累计消耗子代理 Token 与预计节省主代理 Token 百分比。
- **统一热力图与对话统计**：每日视图顶部标注跨月月份、每周视图展示 `mm/dd-mm/dd` 日期区间、每月视图展示 `yy/mm` 方块，金额统一精确到小数点后两位。
- **模型管理与自定义策略弹窗**：支持 15 家预设或自定义 OpenAI 兼容 / 外部 CLI 接入；策略卡片精简呈现三档预设，点击「自定义」可在 **主代理自主判断** 与 **自定义阈值委派** 间互斥切换，配置调用时长/无输出空闲熔断、四选一权限控制及自动换算每日限额。
- **精简设置面板（`⚙`）**：集中管理插件开关、简/繁/英三语切换、自动刷新周期、单次明细开关，以及并排单行 **DEBUG 日志 / 配置文件 / 环境测试** 工具栏。

---

## 仓库目录结构

```text
zero-g-offload/
├── plugin.json                 # Antigravity 插件清单
├── mcp_config.json             # 内置 MCP 服务挂载配置
├── install.ps1                 # Windows 一键安装脚本
├── install.sh                  # macOS/Linux 一键安装脚本
├── uninstall.ps1               # Windows 一键卸载脚本（支持 -KeepData 保留密钥与数据）
├── uninstall.sh                # macOS/Linux 一键卸载脚本（支持 --keep-data 保留密钥与数据）
├── AGENT.md                    # 面向 AI Agent 的自动安装执行手册
├── README.md                   # 英文文档
├── README.zh_CN.md             # 简体中文文档
├── LICENSE                     # MIT 开源协议
├── .env.example                # 密钥环境变量模板（真实 .env 已被 Git 忽略）
├── config/
│   ├── settings.jsonc          # 统一 JSONC 配置文件（与 policy.json 同步）
│   ├── policy.json             # 策略阈值与熔断配置
│   ├── providers.json          # 已配置模型服务商与当前激活项
│   ├── pricing.json            # 缓存汇率与百万 Token 模型定价表
│   ├── defaults.json           # 运行时默认参数
│   └── roles.json              # 子代理角色定义（coder / researcher 等）
├── zero_g_offload/             # 核心 Python 包（config / adapters / pricing / telemetry / debug_log / cli）
├── mcp_server/server.py        # FastMCP App 服务（提供控制面板与控制工具）
├── acp_server/server.py        # 零依赖 ACP JSON-RPC 2.0 stdio 服务
├── scripts/zero_g_offload.py   # 统一 CLI 入口
├── rules/AGENTS.md             # 主代理自主下沉与验收规则
├── skills/zero-g-offload/      # 内置技能说明（SKILL.md）
├── ui/                         # 预编译单文件面板前端（ui/dist/dashboard.html）
└── tests/test_framework.py     # 单元与集成测试套件
```

---

## 开发、测试与卸载

```powershell
# 重新编译前端控制面板（仅在修改 ui/src/* 或 ui/template.html 后需要）
cd ui
npm install
node build.mjs
cd ..

# 运行全量测试套件
python -m unittest discover -s tests -v

# 一键卸载插件（Windows 追加 -KeepData、POSIX 追加 --keep-data 可保留 .env 与 data/）
powershell -ExecutionPolicy Bypass -File ./uninstall.ps1
# macOS / Linux:
# ./uninstall.sh --keep-data
```

---

## 安全、局限性与开源协议

- **安全边界**：所有 API 密钥仅保存在本地 `.env`（已被 `.gitignore` 忽略），开启 `DEBUG` 日志时也会自动遮罩凭据字段，绝不会写入仓库或泄露至接口响应。
- **使用限制**：上下文负载自动下沉（`context_load_threshold_pct`）依赖宿主代理遵循 [`rules/AGENTS.md`](rules/AGENTS.md) 评估当前上下文压力；离线模式下在线汇率与模型定价自动回退为默认值 `6.7`；本地 Ollama 模型自动按零费用计价同时保留 Token 统计。
- **开源协议**：基于 [MIT License](LICENSE) 开源发布。
