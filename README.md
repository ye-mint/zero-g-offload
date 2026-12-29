**English** · [简体中文](README.zh_CN.md)

# AGY Zero-G Offload · Subagent Router

Delegate a codebase survey, a refactor, or a test run to a configured agent. Check the provider, quota, and estimated cost before starting the next task. Codex and Antigravity can use the same local installation and usage history.

[![Release](https://img.shields.io/badge/release-v3.4.4c-6366f1)](https://github.com/ye-mint/zero-g-offload/releases/tag/v3.4.4c)
[![CI](https://github.com/ye-mint/zero-g-offload/actions/workflows/ci.yml/badge.svg)](https://github.com/ye-mint/zero-g-offload/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-22a06b)](LICENSE)

[Install](#install) · [Codex](#codex) · [Quick check](#quick-check) · [Routing and limits](#routing-and-limits) · [Changelog](CHANGELOG.md) · [Contributors](#contributors)

<p align="center">
  <img src="assets/dashboard-overview.png" alt="Zero-G Offload dashboard with daily cost, remaining quota, activity, conversations, and model settings" width="880" />
</p>

## What's new in v3.4.4c

Starting with v3.4.4c, OpenAI Codex takes over from Google Gemini as the project's code optimization assistant.

- Install a local Codex plugin with a skill and MCP tools from an existing Zero-G Offload folder.
- Cancel a running ACP turn while a CLI process or an established HTTP request is waiting for a response. The next turn can use the same session.
- Refresh the dashboard without rebuilding unchanged usage totals or repeatedly scanning the executable search path. Provider and conversation breakdowns now follow the requested period.
- Keep automatic exchange-rate updates in `data/exchange_rate.json`. Opening the dashboard leaves your tracked pricing catalog untouched.

## Install

**Already using Zero-G Offload in Antigravity?** Open the installed folder and go straight to [Codex](#codex). Both clients will share the Python code, local credentials, provider routing, and daily limits.

For a new install, use Python 3.10 or later. Download the [prebuilt ZIP](https://github.com/ye-mint/zero-g-offload/releases/download/v3.4.4c/zero-g-offload-v3.4.4c-plugin.zip) and [SHA-256 checksum](https://github.com/ye-mint/zero-g-offload/releases/download/v3.4.4c/zero-g-offload-v3.4.4c-plugin.zip.sha256), or clone the [repository](https://github.com/ye-mint/zero-g-offload). The dashboard is already built.

| Where you want to run it | Setup |
| --- | --- |
| Codex only | Keep the extracted folder in a permanent location. From that folder, run `python -m pip install mcp`, then follow [Codex](#codex). |
| Antigravity on Windows | Run `powershell -ExecutionPolicy Bypass -File .\install.ps1` from the extracted folder. |
| Antigravity on macOS or Linux | Run `bash ./install.sh` from the extracted folder. Use `python3` in the examples if needed. |

The Antigravity installers default to `~/.gemini/config/plugins/zero-g-offload`. Run the remaining commands from the **installed** folder. To upgrade an existing installation, preserve `.env`, `config/`, and `data/` before replacing files. Review any custom provider or pricing changes before merging new defaults.

Choose a provider in **Model Management** or [providers.json](config/providers.json). The default provider needs DeepSeek Harness (`dsh`) and `DEEPSEEK_API_KEY`. Supply credentials through environment variables or a local `.env` based on [the template](.env.example). A configured local Ollama endpoint can run without an API key.

## Codex

Use a Codex CLI with `codex plugin` support. Run both commands from the folder you intend to keep.

```sh
python scripts/install_codex.py
python scripts/install_codex.py --check
```

The installer registers `zero-g-offload@zero-g-local` through the [local Codex marketplace](https://developers.openai.com/plugins/build/plugins). Codex caches the manifest, the skill, and an MCP launch configuration. The server uses this installation's Python interpreter and `mcp_server/server.py`. The generated marketplace lives in `data/codex-marketplace/`. Rerun the installer after upgrading or changing Python environments.

Start a new Codex chat and try one of these prompts.

> Use Zero-G Offload to check the researcher role in read-only mode. Show the active model and remaining quota without starting a task.

> Show this week's Zero-G Offload usage, grouped by provider.

For a manual MCP-only setup, run `python scripts/zero_g_offload.py export-mcp-config --host codex` and copy the decoded `toml` value into `~/.codex/config.toml`. Choose one registration method. If a manual `zero_g_offload` service exists, the installer will leave it in place and report the conflict. Inspect it with `codex mcp get zero_g_offload` before deciding whether to migrate.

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

## Host integrations

| Host | Entry point | What it does |
| --- | --- | --- |
| Antigravity | `zero-g-offload_monitor` from [mcp_config.json](mcp_config.json) | Open the dashboard. After upgrading, restart **monitor** in the plugin's MCP tab. |
| Codex | `zero_g_offload` and the Zero-G Offload skill | Inspect cost and readiness over MCP, execute authorized tasks through the CLI. |
| Claude Code and other MCP clients | `export-mcp-config --host claude-code` | Merge the returned `mcpServers` entry into the client configuration. |
| Zed, JetBrains and other ACP clients | `export-mcp-config --host acp` | Start [the ACP server](acp_server/server.py) for sessions, prompts, cancellation and preflight. |
| Scripts, DeepSeek Harness and WorkBuddy | [CLI](scripts/zero_g_offload.py) | Run, resume, batch, inspect usage, or export all host snippets with `export-mcp-config --host all`. |

The MCP tools `get_offload_status` and `get_usage_summary` return compact results. `open_dashboard` also serves an interactive panel on hosts with MCP Apps support. Use the compact tools in text-only clients. Use the CLI or ACP to launch tasks.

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

From a source checkout, run `python -m unittest discover -s tests -v`. To rebuild the panel, run `npm ci` and `node build.mjs` inside `ui/`. From the repository root, `python scripts/package_plugin.py` builds the ZIP and checksum in `dist/`. Use a clean checkout for releases.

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
