[English](README.md) · **简体中文**

# AGY Zero-G Offload · 子代理路由与用量统计

把代码调研、重构和测试交给指定的子代理执行，在同一个面板查看模型、剩余额度和预估费用。Antigravity（反重力）、通用 MCP 客户端、ACP 编辑器和 Codex 可以共用一份安装。

[![Release](https://img.shields.io/badge/release-v3.4.4c-6366f1)](https://github.com/ye-mint/zero-g-offload/releases/tag/v3.4.4c)
[![CI](https://github.com/ye-mint/zero-g-offload/actions/workflows/ci.yml/badge.svg)](https://github.com/ye-mint/zero-g-offload/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-22a06b)](LICENSE)

[下载与安装](#安装) · [反重力](#antigravity) · [MCP](#mcp) · [ACP](#acp) · [Codex](#codex) · [验证安装](#验证安装) · [任务路由与限额](#任务路由与限额) · [更新日志](CHANGELOG.md) · [贡献者](#贡献者)

<p align="center">
  <img src="assets/dashboard-overview.png" alt="Zero-G Offload 控制面板，展示今日费用、剩余额度、活动热力图、对话用量和模型配置" width="880" />
</p>

## v3.4.4c 更新

自 v3.4.4c 起，项目的代码优化助手由 Google Gemini 更换为 OpenAI Codex。

- **兼容包**修复 ACP 客户端完成任务后看不到正文的问题，新增通用 MCP、Zed 和 JetBrains 配置导出。反重力安装脚本升级时保留已有配置。
- 新增 Codex 本地插件安装命令，可从现有目录注册技能和 MCP 工具。
- ACP 等待命令行子进程或已连接的 HTTP 服务返回时，可以取消当前轮次。取消后仍可在同一会话继续。
- 用量记录不变时复用统计结果，减少刷新时反复搜索程序路径的开销。服务商和对话明细与所选时间范围保持一致。
- 自动获取的汇率存入 `data/exchange_rate.json`。日常打开仪表盘会保留原来的定价文件。

## 安装

**[下载 v3.4.4c 完整兼容包](https://github.com/ye-mint/zero-g-offload/releases/download/v3.4.4c/zero-g-offload-v3.4.4c-compat.zip)** · [SHA-256 校验文件](https://github.com/ye-mint/zero-g-offload/releases/download/v3.4.4c/zero-g-offload-v3.4.4c-compat.zip.sha256)

这一个 ZIP 包含反重力插件、MCP 服务、ACP 代理、Codex 安装器和预构建面板。直接解压即可，不用先装原版。发行页保留了最初的 `-plugin.zip` 和原标签对应的源码，用于复现旧版。下面的配置导出命令和 ACP 回复修复需要 **`-compat.zip`** 或包含该修复的源码。

准备 Python 3.10 或更高版本。macOS 和 Linux 可将下文的 `python` 替换为 `python3`。多个客户端可以指向同一安装目录，共享服务商、每日限额和用量记录。**只有使用 Codex 插件才需要 Codex CLI。**

| 你要做什么 | 选择入口 |
| --- | --- |
| 在反重力侧栏查看面板 | [Antigravity](#antigravity) |
| 在 Claude Code、WorkBuddy 等客户端查询状态、用量和费用 | [MCP](#mcp) |
| 在 Zed、JetBrains 或其他编辑器内派单、接收回复、取消任务 | [ACP](#acp) |
| 在 Codex 中使用技能和工具 | [Codex](#codex) |
| 在脚本中派单、续接或批处理 | [CLI 与验证](#验证安装) |

**新用户**请先将解压出的 `zero-g-offload` 放到长期保留、可写的位置。使用反重力安装脚本时，以脚本输出的目标目录为准。**升级**前请备份 `.env`、`config/` 和 `data/`，先解压到另一目录。反重力用户从新目录运行安装脚本。独立安装用户在新目录运行 `python scripts/install_files.py "旧版 zero-g-offload 的完整路径"`，即可保留这三处本地数据。不要直接把整个 ZIP 覆盖到旧目录。

在面板的「模型管理」或 [providers.json](config/providers.json) 选择服务商。默认配置需要 DeepSeek Harness（`dsh`）和 `DEEPSEEK_API_KEY`。可设置环境变量，或参考[模板](.env.example)将密钥填入本地 `.env`。使用已配置的本地 Ollama 时可以免填密钥。

## Antigravity

从解压目录运行对应平台的安装脚本。脚本会检查 Python 和 MCP 依赖，复制插件并为 `monitor` 配置解释器。升级时保留已有配置，只补缺失的文件。

| 平台 | 命令 |
| --- | --- |
| Windows PowerShell | `powershell -ExecutionPolicy Bypass -File .\install.ps1` |
| macOS、Linux | `bash ./install.sh` |

默认安装在 `~/.gemini/config/plugins/zero-g-offload`。在反重力里启用插件，从侧栏打开面板。升级后等待当前任务结束，在插件详情的 MCP 选项卡重启 **monitor**。如果保留了自定义启动命令，请检查 [mcp_config.json](mcp_config.json) 中的 Python 路径。只使用反重力的用户到这里即可。

后续命令都在**实际安装目录**执行。还可以点面板右上角的 **?**，选择目标客户端，直接复制本机配置。切换 Python 环境或移动安装目录后，请重新生成配置。

## MCP

使用支持本地 stdio 的客户端。在固定目录中运行以下命令。反重力已装好相同环境的 MCP 依赖时，可跳过第一行。

```sh
python -m pip install mcp
python scripts/zero_g_offload.py export-mcp-config --host mcp --config-only
```

将输出中 `mcpServers` 下的 `zero-g-offload` 条目合并到客户端配置，保留其他服务。Claude Code 可以使用项目的 `.mcp.json`。只有表单的客户端可分别填写 `command` 和 `args`，每个参数单独填写。配置包含本机绝对路径，请在目标设备上生成。

连接后调用 `get_offload_status`、`get_usage_summary` 检查就绪状态和用量。支持 MCP Apps 的客户端还可以用 `open_dashboard` 打开交互面板。实际派单使用 [ACP](#acp) 或 [CLI](#验证安装)。

## ACP

只用 ACP 时，代理本身仅依赖 Python 标准库和所选服务商。选择对应的一行，在安装目录导出配置。

| 客户端 | 命令 | 接入位置 |
| --- | --- | --- |
| [Zed](https://zed.dev/docs/ai/external-agents) | `python scripts/zero_g_offload.py export-mcp-config --host zed --config-only` | 将含 `"type": "custom"` 的代理合并到 `settings.json` 的 `agent_servers`。 |
| [JetBrains](https://www.jetbrains.com/help/ai-assistant/acp.html) | `python scripts/zero_g_offload.py export-mcp-config --host jetbrains --config-only` | 将代理合并到 `~/.jetbrains/acp.json` 的 `agent_servers`。 |
| 其他本地 ACP 客户端 | `python scripts/zero_g_offload.py export-mcp-config --host acp --config-only` | 提取代理的 `command` 和 `args`，注册为本地 stdio 进程。 |

选择 `zero-g-offload` 启动会话。代理使用 [ACP v1](https://agentclientprotocol.com/protocol/v1/prompt-turn)，在任务完成时通过 `session/update` 发送正文，然后结束当前轮次。支持取消和在同一工作目录用 `session/resume` 续接，不回放历史消息。只允许远程 HTTP 或 WebSocket 地址的客户端无法直接启动这个本地进程。

首次派单前请检查服务商和权限。默认 `coder` 角色可写工作区。发送任务可能传输项目内容并产生费用。只想检查环境时，运行下方的 [CLI 验证命令](#验证安装)。

## Codex

准备支持 `codex plugin` 命令的 Codex CLI。尚未安装 MCP 依赖时先运行 `python -m pip install mcp`。然后在实际安装目录执行以下命令。

```sh
python scripts/install_codex.py
python scripts/install_codex.py --check
```

安装器通过 [Codex 本地插件市场](https://developers.openai.com/plugins/build/plugins) 注册 `zero-g-offload@zero-g-local`。Codex 只缓存插件清单、技能说明和 MCP 启动配置。服务使用安装时的 Python 解释器和原目录中的 `mcp_server/server.py`。本地市场文件保存在 `data/codex-marketplace/`。升级插件或更换 Python 环境后，重新运行安装命令。

新开一个 Codex 对话，可以直接这样问。

> 用 Zero-G Offload 检查 researcher 只读任务的就绪状态，告诉我当前模型和剩余额度，不启动任务。

> 用 Zero-G Offload 按服务商汇总本周用量和费用。

如果只需 MCP，运行 `python scripts/zero_g_offload.py export-mcp-config --host codex --config-only`，将输出的 TOML 合并到 `~/.codex/config.toml`。两种方式任选一种。若已手动注册同名服务，安装器会保留原配置并提示冲突。可先用 `codex mcp get zero_g_offload` 检查现有入口，再决定是否迁移。

## 验证安装

下面三条命令检查环境、模拟任务路由并查看历史用量，不会调用模型。

```sh
python scripts/zero_g_offload.py doctor
python scripts/zero_g_offload.py run --workdir . --role researcher --mode read-only --task "列出代码入口" --dry-run
python scripts/zero_g_offload.py usage
```

检查 `doctor` 输出中的 `ready` 是否为 `true`。若服务商未就绪，检查程序路径、接口地址和密钥环境变量名。找不到 `dsh` 时，可将 `DSH_BIN` 设置为可执行文件的完整路径。

下面是**实际派单**示例。将工作目录替换为目标项目。所选服务商可能接收任务内容并产生费用。

```sh
python scripts/zero_g_offload.py run --workdir "/path/to/repo" --role researcher --mode read-only --task-name survey --task "列出主要入口和对应测试"
python scripts/zero_g_offload.py resume --workdir "/path/to/repo" --task-name survey --mode read-only --task "总结还缺哪些测试"
```

任务说明较长时可用 `--task-file`，结构化结果可用 `--output-file` 保存。多个独立任务可以通过 `batch --spec tasks.json --max-workers 3` 读取 JSON 任务列表，注意避免同时写入相同文件。更多命令见[技能说明](skills/zero-g-offload/SKILL.md)。

## 任务路由与限额

- `coder`、`researcher`、`tester`、`refactorer` 可以分别绑定服务商。支持 DeepSeek Harness、OpenAI 兼容接口、Ollama、Claude Code、Codex CLI 和自定义 CLI。新任务遇到符合条件的故障时，可切换到已配置的备选服务商。
- [宿主规则](rules/AGENTS.md) 给出委派建议。宿主负责判断上下文负载，均衡预设的触发阈值为 60%。安装 Codex 插件会保留原有全局指令。
- [settings.jsonc](config/settings.jsonc) 支持按每日人民币费用或有效 Token 数限额。有效 Token 统计输入与输出，不计缓存。两种模式均可限制每日调用次数。限额可以阻止后续调用，已开始的任务仍可能计费。
- 调研建议选择 `read-only`。可写模式可以按本机权限运行命令，启用前应检查适配器和宿主权限。
- 控制面板支持简体中文、繁体中文和英文。进入「设置」可切换语言、调整刷新间隔、展开单次明细或启用调试日志。

<details>
<summary>查看自定义策略和超时设置</summary>

<img src="assets/custom-policy-modal.png" alt="自定义委派阈值、超时、每日预算与权限模式" width="520" />

</details>

## 本地数据与计价

| 位置 | 内容 |
| --- | --- |
| `.env` | 本地密钥。请勿提交到仓库、写入任务提示词或包含在共享日志中。 |
| `config/` | 设置、角色、服务商信息和模型价格。 |
| `data/usage_history.jsonl` | 指向同一安装目录的客户端共享这份用量记录。 |
| `data/exchange_rate.json` | 自动获取的美元兑人民币汇率。两个汇率源都不可用时，面板沿用上次汇率或配置的回退值，一分钟后重试。 |
| `.zero-g-logs/`、`.zero-g-state.json` | 任务日志与续接状态。只读任务默认把这些文件放在安装目录的 `data/` 下。 |

费用按 Token 数与当前价格表估算。本地 Ollama 按零费用计价，保留 Token 统计。设置 `DSH_OFFLINE_PRICING=1` 可跳过自动汇率请求。手动执行 `pricing --sync` 会更新 [pricing.json](config/pricing.json)。日志可能包含任务内容、路径和模型回复，分享前请检查。

## 开发与卸载

在源码仓库运行 `python -m unittest discover -s tests -v` 执行测试。在 `ui/` 目录依次运行 `npm ci` 和 `node build.mjs` 重建面板。在仓库根目录运行 `python scripts/package_plugin.py --output dist/zero-g-offload-v3.4.4c-compat.zip`，可在 `dist/` 生成 ZIP 和校验文件。发布时请使用干净的源码副本。

仅断开 MCP 或 ACP 时，从客户端删除对应的 `zero-g-offload` 条目，保留共用的安装目录。

**仅断开 Codex** 时执行以下命令，保留反重力和其他宿主共用的安装目录。

```sh
codex plugin remove zero-g-offload@zero-g-local
codex plugin marketplace remove zero-g-local
```

如果之前手动接入了 MCP，使用 `codex mcp remove zero_g_offload`。如需移除共享安装，请先断开其他宿主并备份 `config/` 下的自定义文件。Windows 卸载脚本可加 `-KeepData`，POSIX 卸载脚本可加 `--keep-data`，保留 `.env` 和 `data/`。

## 贡献者

- [ye-mint](https://github.com/ye-mint) 负责项目维护。
- **Google Gemini** 作为 AI 编程助手参与了此前版本的改进。
- **OpenAI Codex** 自 v3.4.4c 起担任代码优化助手，本次参与了 Codex 接入、任务取消修复、仪表盘性能优化、测试和文档编写。

[MIT 开源协议](LICENSE)
