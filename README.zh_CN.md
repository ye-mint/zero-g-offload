[English](README.md) · **简体中文**

# AGY Zero-G Offload · 子代理路由与用量统计

把代码调研、重构和测试交给指定的子代理执行，在同一个面板查看模型、剩余额度和预估费用。Codex 和 Antigravity（反重力）可以共用一份本地安装和调用记录。

[![Release](https://img.shields.io/badge/release-v3.4.4c-6366f1)](https://github.com/ye-mint/zero-g-offload/releases/tag/v3.4.4c)
[![CI](https://github.com/ye-mint/zero-g-offload/actions/workflows/ci.yml/badge.svg)](https://github.com/ye-mint/zero-g-offload/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-22a06b)](LICENSE)

[安装](#安装) · [接入 Codex](#接入-codex) · [验证安装](#验证安装) · [任务路由与限额](#任务路由与限额) · [更新日志](CHANGELOG.md) · [贡献者](#贡献者)

<p align="center">
  <img src="assets/dashboard-overview.png" alt="Zero-G Offload 控制面板，展示今日费用、剩余额度、活动热力图、对话用量和模型配置" width="880" />
</p>

## v3.4.4c 更新

自 v3.4.4c 起，项目的代码优化助手由 Google Gemini 更换为 OpenAI Codex。

- 新增 Codex 本地插件安装命令，可从现有目录注册技能和 MCP 工具。
- ACP 等待命令行子进程或已连接的 HTTP 服务返回时，可以取消当前轮次。取消后仍可在同一会话继续。
- 用量记录不变时复用统计结果，减少刷新时反复搜索程序路径的开销。服务商和对话明细与所选时间范围保持一致。
- 自动获取的汇率存入 `data/exchange_rate.json`。日常打开仪表盘会保留原来的定价文件。

## 安装

**反重力中已安装 Zero-G Offload？** 进入原安装目录，直接按[接入 Codex](#接入-codex)操作。两个宿主共享 Python 代码、本地凭据、模型路由和每日限额。

首次安装需要 Python 3.10 或更高版本。可以下载[预构建安装包](https://github.com/ye-mint/zero-g-offload/releases/download/v3.4.4c/zero-g-offload-v3.4.4c-plugin.zip)和 [SHA-256 校验文件](https://github.com/ye-mint/zero-g-offload/releases/download/v3.4.4c/zero-g-offload-v3.4.4c-plugin.zip.sha256)，也可以克隆[项目仓库](https://github.com/ye-mint/zero-g-offload)。两种方式都包含已构建的仪表盘。

| 使用场景 | 安装步骤 |
| --- | --- |
| 仅在 Codex 使用 | 把解压后的目录放在固定位置。在目录内运行 `python -m pip install mcp`，然后按下节说明接入。 |
| Windows 版 Antigravity | 在解压目录运行 `powershell -ExecutionPolicy Bypass -File .\install.ps1`。 |
| macOS 或 Linux 版 Antigravity | 在解压目录运行 `bash ./install.sh`。下文的 `python` 可按需替换为 `python3`。 |

Antigravity 默认安装位置是 `~/.gemini/config/plugins/zero-g-offload`。后续命令都在**实际安装目录**执行。升级前请备份 `.env`、`config/` 和 `data/`，合并新配置时检查自定义服务商和模型价格。

在面板的「模型管理」或 [providers.json](config/providers.json) 中选择服务商。默认配置需要 DeepSeek Harness（`dsh`）和 `DEEPSEEK_API_KEY`。可设置环境变量，或参考[模板](.env.example)将密钥填入本地 `.env`。使用已配置的本地 Ollama 时可以免填密钥。

## 接入 Codex

需要支持 `codex plugin` 命令的 Codex CLI。在准备长期保留的安装目录中运行以下两条命令。

```sh
python scripts/install_codex.py
python scripts/install_codex.py --check
```

安装器通过 [Codex 本地插件市场](https://developers.openai.com/plugins/build/plugins) 注册 `zero-g-offload@zero-g-local`。Codex 只缓存插件清单、技能说明和 MCP 启动配置。服务使用安装时的 Python 解释器和原目录中的 `mcp_server/server.py`。本地市场文件保存在 `data/codex-marketplace/`。升级插件或更换 Python 环境后，重新运行安装命令。

新开一个 Codex 对话，可以直接这样问。

> 用 Zero-G Offload 检查 researcher 只读任务的就绪状态，告诉我当前模型和剩余额度，不启动任务。

> 用 Zero-G Offload 按服务商汇总本周用量和费用。

如果只需 MCP，运行 `python scripts/zero_g_offload.py export-mcp-config --host codex`，将输出 JSON 中解码后的 `toml` 内容写入 `~/.codex/config.toml`。两种方式任选一种。若已手动注册同名服务，安装器会保留原配置并提示冲突。可先用 `codex mcp get zero_g_offload` 检查现有入口，再决定是否迁移。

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

## 各宿主接入方式

| 宿主 | 入口 | 用法 |
| --- | --- | --- |
| Antigravity | [mcp_config.json](mcp_config.json) 注册的 `zero-g-offload_monitor` | 从侧栏打开控制面板。升级后进入插件详情的 MCP 选项卡，重启 **monitor**。 |
| Codex | `zero_g_offload` 和 Zero-G Offload 技能 | 通过 MCP 查询状态和用量，通过 CLI 执行已授权的任务。 |
| Claude Code 和其他 MCP 客户端 | `export-mcp-config --host claude-code` | 将返回的 `mcpServers` 条目合并到客户端配置。 |
| Zed、JetBrains 等 ACP 客户端 | `export-mcp-config --host acp` | 启动 [ACP 服务](acp_server/server.py)，使用会话、派单、取消和预检功能。 |
| 脚本、DeepSeek Harness 和 WorkBuddy | [统一 CLI](scripts/zero_g_offload.py) | 支持派单、续接、批处理、用量查询。可用 `export-mcp-config --host all` 导出所有接入配置。 |

MCP 的 `get_offload_status` 和 `get_usage_summary` 返回精简结果。支持 MCP Apps 的宿主可以用 `open_dashboard` 打开交互面板。纯文本客户端可以直接使用前两个工具。实际派单通过 CLI 或 ACP 进行。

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

在源码仓库运行 `python -m unittest discover -s tests -v` 执行测试。在 `ui/` 目录依次运行 `npm ci` 和 `node build.mjs` 重建面板。在仓库根目录运行 `python scripts/package_plugin.py`，可在 `dist/` 生成 ZIP 和校验文件。发布时请使用干净的源码副本。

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
