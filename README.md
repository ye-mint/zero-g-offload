**English** · [简体中文](README.zh_CN.md)

# AGY Zero-G Offload · Subagent Router

Delegate a codebase survey, a refactor, or a test run to a configured agent. Check the provider, quota, and estimated cost before starting the next task. Antigravity, MCP clients, ACP editors and Codex can share one installation.

[![Release](https://img.shields.io/badge/release-v3.4.4c-6366f1)](https://github.com/ye-mint/zero-g-offload/releases/tag/v3.4.4c)
[![CI](https://github.com/ye-mint/zero-g-offload/actions/workflows/ci.yml/badge.svg)](https://github.com/ye-mint/zero-g-offload/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-22a06b)](LICENSE)

[Download and install](#install) · [Antigravity](#antigravity) · [MCP](#mcp) · [ACP](#acp) · [Codex](#codex) · [Quick check](#quick-check) · [Routing and limits](#routing-and-limits) · [Changelog](CHANGELOG.md) · [Contributors](#contributors)

<p align="center">
  <img src="assets/dashboard-overview.png" alt="Zero-G Offload dashboard with daily cost, remaining quota, activity, conversations, and model settings" width="880" />
</p>

## What's new in v3.4.4c

Starting with v3.4.4c, OpenAI Codex takes over from Google Gemini as the project's code optimization assistant.

- The **compatibility ZIP** restores visible replies in ACP clients, exports settings for MCP, Zed and JetBrains, and keeps existing configuration during Antigravity upgrades.
- Install a local Codex plugin with a skill and MCP tools from an existing Zero-G Offload folder.
- Cancel a running ACP turn while a CLI process or an established HTTP request is waiting for a response. The next turn can use the same session.
- Refresh the dashboard without rebuilding unchanged usage totals or repeatedly scanning the executable search path. Provider and conversation breakdowns now follow the requested period.
- Keep automatic exchange-rate updates in `data/exchange_rate.json`. Opening the dashboard leaves your tracked pricing catalog untouched.

## Install

**[Download the complete v3.4.4c compatibility ZIP](https://github.com/ye-mint/zero-g-offload/releases/download/v3.4.4c/zero-g-offload-v3.4.4c-compat.zip)** · [SHA-256 checksum](https://github.com/ye-mint/zero-g-offload/releases/download/v3.4.4c/zero-g-offload-v3.4.4c-compat.zip.sha256)

This one archive includes the Antigravity plugin, MCP server, ACP agent, Codex installer and prebuilt dashboard. You can install it directly. The original `-plugin.zip` and tagged source remain available for reproducibility. Use **`-compat.zip`** or the corresponding newer source for the configuration commands and ACP reply fix below.

Use Python 3.10 or later. On macOS or Linux, substitute `python3` if needed. Multiple clients can share providers, daily quotas and usage history by pointing to the same installed folder. **Only the Codex plugin needs the Codex CLI.**

| What you want to do | Start here |
| --- | --- |
| Open the dashboard in the Antigravity sidebar | [Antigravity](#antigravity) |
| Check readiness, usage and cost from Claude Code, WorkBuddy or another client | [MCP](#mcp) |
| Send prompts, read replies and cancel tasks from Zed, JetBrains or another editor | [ACP](#acp) |
| Use the skill and tools in Codex | [Codex](#codex) |
| Run, resume or batch tasks from a script | [CLI and checks](#quick-check) |

**First install.** Extract `zero-g-offload` to a permanent, writable folder. If you use the Antigravity installer, work from the destination it prints. **Upgrading.** Back up `.env`, `config/` and `data/`. Extract the new ZIP separately. Run the Antigravity installer from that new folder or, for a standalone installation, run `python scripts/install_files.py "/path/to/existing/zero-g-offload"` there. These steps preserve local configuration. Extracting the archive directly over the existing directory can overwrite your settings.

Choose a provider in **Model Management** or [providers.json](config/providers.json). The default provider needs DeepSeek Harness (`dsh`) and `DEEPSEEK_API_KEY`. Supply credentials through environment variables or a local `.env` based on [the template](.env.example). A configured local Ollama endpoint can run without an API key.

## Antigravity

Run the installer from the extracted folder. It checks Python and the MCP dependency, copies the plugin and configures the Python interpreter for `monitor`. On upgrade it keeps existing configuration files and adds missing defaults.

| Platform | Command |
| --- | --- |
| Windows PowerShell | `powershell -ExecutionPolicy Bypass -File .\install.ps1` |
| macOS or Linux | `bash ./install.sh` |

The default destination is `~/.gemini/config/plugins/zero-g-offload`. Enable the plugin and open the dashboard from the sidebar. After an upgrade, wait for active tasks to finish, then restart **monitor** in the plugin's MCP tab. If you kept a custom command, check its Python path in [mcp_config.json](mcp_config.json). Antigravity users can stop here.

Run subsequent commands in the **installed folder**. You can also click **?** in the dashboard, select a client and copy the local configuration. Regenerate the settings if the folder or Python environment changes.

## MCP

Use a client that supports local stdio servers. Skip the first line if you already installed the MCP SDK in this Python environment.

```sh
python -m pip install mcp
python scripts/zero_g_offload.py export-mcp-config --host mcp --config-only
```

Merge the `zero-g-offload` entry under `mcpServers` into the client configuration. Keep any other servers. Claude Code can use the project's `.mcp.json`. If your client offers a form, enter `command` and each argument in `args` separately. Generate the configuration on the machine that will run it because it includes absolute paths.

Call `get_offload_status` and `get_usage_summary` to check readiness and usage. Hosts with MCP Apps support can open the interactive panel with `open_dashboard`. Use [ACP](#acp) or the [CLI](#quick-check) to launch tasks.

## ACP

For ACP alone, the agent needs only the Python standard library and your chosen provider. Run the command for your client from the installed folder.

| Client | Command | Where it goes |
| --- | --- | --- |
| [Zed](https://zed.dev/docs/ai/external-agents) | `python scripts/zero_g_offload.py export-mcp-config --host zed --config-only` | Merge the agent with `"type": "custom"` into `agent_servers` in `settings.json`. |
| [JetBrains](https://www.jetbrains.com/help/ai-assistant/acp.html) | `python scripts/zero_g_offload.py export-mcp-config --host jetbrains --config-only` | Merge the agent into `agent_servers` in `~/.jetbrains/acp.json`. |
| Other local ACP clients | `python scripts/zero_g_offload.py export-mcp-config --host acp --config-only` | Register the agent's `command` and `args` as a local stdio process. |

Select `zero-g-offload` to start a session. The [ACP v1](https://agentclientprotocol.com/protocol/v1/prompt-turn) agent delivers the final text in a `session/update` notification before ending the turn. It supports cancellation and `session/resume` in the same working directory without replaying message history. Clients limited to remote HTTP or WebSocket URLs cannot start this local process directly.

Before sending a prompt, check the chosen provider and permissions. The default `coder` role can write to the workspace. A task may send project content to the provider and incur charges. To check setup without running a model, use the [CLI checks](#quick-check).

## Codex

Use a Codex CLI with `codex plugin` support. Install the MCP dependency with `python -m pip install mcp` if needed. Run the following commands in the installed folder.

```sh
python scripts/install_codex.py
python scripts/install_codex.py --check
```

The installer registers `zero-g-offload@zero-g-local` through the [local Codex marketplace](https://developers.openai.com/plugins/build/plugins). Codex caches the manifest, the skill, and an MCP launch configuration. The server uses this installation's Python interpreter and `mcp_server/server.py`. The generated marketplace lives in `data/codex-marketplace/`. Rerun the installer after upgrading or changing Python environments.

Start a new Codex chat and try one of these prompts.

> Use Zero-G Offload to check the researcher role in read-only mode. Show the active model and remaining quota without starting a task.

> Show this week's Zero-G Offload usage, grouped by provider.

For a manual MCP-only setup, run `python scripts/zero_g_offload.py export-mcp-config --host codex --config-only` and merge the printed TOML into `~/.codex/config.toml`. Choose one registration method. If a manual `zero_g_offload` service exists, the installer will leave it in place and report the conflict. Inspect it with `codex mcp get zero_g_offload` before deciding whether to migrate.

## Quick check

These commands inspect the environment and simulate routing without calling a model.

```sh
python scripts/zero_g_offload.py doctor
python scripts/zero_g_offload.py run --workdir . --role researcher --mode read-only --task "Map the entry points" --dry-run
python scripts/zero_g_offload.py usage
```

Check for `ready: true` in the doctor output. If the provider is unavailable, check the configured command, endpoint, and key name. Set `DSH_BIN` to the full path to `dsh` when it is outside your search path.

For a **live task**, replace the workdir with your target repository. The selected provider may receive task data and charge for the call.

```sh
python scripts/zero_g_offload.py run --workdir "/path/to/repo" --role researcher --mode read-only --task-name survey --task "List the main entry points and their tests"
python scripts/zero_g_offload.py resume --workdir "/path/to/repo" --task-name survey --mode read-only --task "Summarize the remaining test gaps"
```

Use `--task-file` for longer instructions and `--output-file` for structured results. For independent tasks, pass a JSON task list to `batch --spec tasks.json --max-workers 3`. Avoid overlapping writes. See the [skill](skills/zero-g-offload/SKILL.md) for more commands.

## Routing and limits

- Bind `coder`, `researcher`, `tester`, and `refactorer` to different providers. Adapters support DeepSeek Harness, OpenAI-compatible endpoints including Ollama, Claude Code, Codex CLI, and custom CLIs. A configured fallback can handle eligible failures on new tasks.
- The [host rules](rules/AGENTS.md) describe when to delegate. The host evaluates context pressure. The balanced preset uses a 60% context threshold. Installing the plugin leaves the host's global instructions unchanged.
- In [settings.jsonc](config/settings.jsonc), select a daily cost limit in CNY or an effective token limit. Effective tokens count input and output, excluding cache tokens. The call cap applies in either mode. A quota check can stop the next call but cannot undo charges for work already started.
- Use `read-only` for research. Writable modes can run commands with local privileges. Review the chosen adapter and the host's permissions before enabling them.
- The dashboard has Simplified Chinese, Traditional Chinese, and English interfaces. **Settings** controls language, refresh interval, call details, and debug logging.

<details>
<summary>Custom policy and timeout controls</summary>

<img src="assets/custom-policy-modal.png" alt="Custom routing thresholds, timeout limits, daily budget and permission settings" width="520" />

</details>

## Local data and costs

| Location | Contents |
| --- | --- |
| `.env` | Local provider credentials. Keep them out of source control, task prompts and shared logs. |
| `config/` | Settings, role definitions, provider metadata, and the model pricing catalog. |
| `data/usage_history.jsonl` | Local call history shared by clients pointing to this installation. |
| `data/exchange_rate.json` | Automatic USD/CNY quote. If both sources fail, the dashboard retries after one minute and uses the previous quote or configured fallback in the meantime. |
| `.zero-g-logs/`, `.zero-g-state.json` | Task logs and resume state. Read-only runs use the installation's data directory by default. |

Costs are estimates calculated from token counts and the current catalog. Local Ollama usage is counted at zero cost. Set `DSH_OFFLINE_PRICING=1` to skip automatic exchange-rate requests. An explicit `pricing --sync` updates [pricing.json](config/pricing.json). Logs can contain prompts, file paths, or model output. Review them before sharing.

## Development and removal

From a source checkout, run `python -m unittest discover -s tests -v`. To rebuild the panel, run `npm ci` and `node build.mjs` inside `ui/`. From the repository root, `python scripts/package_plugin.py --output dist/zero-g-offload-v3.4.4c-compat.zip` builds the ZIP and checksum in `dist/`. Use a clean checkout for releases.

To disconnect an MCP or ACP client, remove its `zero-g-offload` entry and keep the shared installation.

To disconnect **only Codex**, run these commands. They leave the shared installation in place.

```sh
codex plugin remove zero-g-offload@zero-g-local
codex plugin marketplace remove zero-g-local
```

If you chose manual MCP registration, use `codex mcp remove zero_g_offload` instead. Before removing the shared installation, disconnect other hosts and back up customized files under `config/`. The Windows uninstaller accepts `-KeepData` and the POSIX uninstaller accepts `--keep-data` to preserve `.env` and `data/`.

## Contributors

- [ye-mint](https://github.com/ye-mint) maintains the project.
- **Google Gemini** contributed to earlier iterations as an AI coding assistant.
- **OpenAI Codex** became the code optimization assistant in v3.4.4c and contributed to the Codex integration, cancellation fixes, dashboard performance, tests, and documentation.

[MIT License](LICENSE)
