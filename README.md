**English** | [简体中文](README.zh_CN.md)

# AGY Zero-G Offload · Subagent Router

**Lift heavy coding weight off your primary agent.**  
Zero-G Offload is a rule-governed subagent delegation engine, context-load governor, dual-currency cost accountant, and interactive MCP App dashboard for **Antigravity**, **Claude Code**, **OpenAI Codex**, **Zed / JetBrains (ACP)**, **DeepSeek Harness**, **WorkBuddy**, and CLI workflows.

[![Release](https://img.shields.io/badge/Release-v3.4.1-6366f1)](https://github.com/ye-mint/zero-g-offload/releases)
[![Protocols](https://img.shields.io/badge/Protocols-MCP%20%7C%20ACP%20%7C%20CLI-3b82f6)](#multi-framework-compatibility)
[![UI Languages](https://img.shields.io/badge/i18n-zh--CN%20%7C%20zh--TW%20%7C%20en--US-10b981)](#interactive-dashboard)
[![Changelog](https://img.shields.io/badge/Docs-Changelog-0ea5e9)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-amber.svg)](LICENSE)

<p align="center">
  <img src="assets/dashboard-overview.png" alt="Zero-G Offload Control Panel Overview" width="880" />
  <br />
  <sub><b>Figure 1:</b> Unified Control Panel — real-time KPIs, activity heatmap, conversation cost ledger, model management, and policy presets.</sub>
</p>

<p align="center">
  <img src="assets/custom-policy-modal.png" alt="Zero-G Offload Custom Policy Configuration" width="520" />
  <br />
  <sub><b>Figure 2:</b> Custom Policy Configuration — mutually exclusive Autonomous vs. Custom Thresholds toggle, duration/idle circuit breakers, and 4-option permission control.</sub>
</p>

---

## What It Solves (Why Opt-In Offloading > Forced Hijacking)

Frontier reasoning agents burn through primary context windows and expensive output tokens quickly when asked to survey large directories, perform multi-file refactors, or run iterative compile/test-fix loops. Conversely, **blindly hijacking every user turn into a subagent** breaks interactive conversation quality and adds latency to small questions.

Zero-G Offload uses **cooperative, rule-governed routing**:

1. **Primary-Agent Autonomy**: The primary agent evaluates each task against [`config/settings.jsonc`](config/settings.jsonc) and [`rules/AGENTS.md`](rules/AGENTS.md). Small Q&A, single-file tweaks, and reviews stay on the primary agent; multi-file implementations, codebase surveys, and test loops are routed to the active subagent.
2. **Context Isolation & Token Savings**: Subagent intermediate logs and tool iterations execute in isolated state (`.zero-g-state.json` / `.zero-g-logs/`) and return only structured JSON summaries to the primary agent.
3. **Hard Budget Guardrails**: Single-mode daily caps (`daily_limit_mode`: `"cost"` or `"tokens"`) and max resume turns prevent runaway spend across sessions.

| Capability | Typical MCP Wrapper | Single-Vendor Agent CLI | Read-Only Token Tracker | **Zero-G Offload** |
| :--- | :---: | :---: | :---: | :---: |
| **Multi-Protocol Host Support (MCP + ACP + CLI)** | MCP only | CLI only | Local logs only | **Yes (MCP App + ACP stdio + CLI)** |
| **Context-Load Trigger (`context_load_threshold_pct`)** | No | No | No | **Yes (Rule + Policy)** |
| **15 Verified Vendor Presets + Custom API / CLI** | Manual JSON | 1 vendor | N/A | **Built-in UI & `.env` vault** |
| **Live FX (`6.7` fallback) + Auto Token/Cost Limit Conversion** | No | No | Partial | **Yes (Single-mode enforcement)** |
| **Zero-Leak Secret Handling & Redacted `DEBUG` Log** | Rare | Varies | N/A | **Strict `.env` isolation + redaction** |

---

## Quick Start (Minimal Closed Loop)

Run these steps from the repository root (all paths use unified `/` separators):

### 1. Install (Release Plugin Bundle, Script, or AI-Assisted)

**Option A — Prebuilt Release Zip (No Git / Node.js required):**
Download `zero-g-offload-v3.4.1-plugin.zip` from [**GitHub Releases**](https://github.com/ye-mint/zero-g-offload/releases/latest), extract `zero-g-offload/` into `%USERPROFILE%\.gemini\config\plugins\` (Windows) or `~/.gemini/config/plugins/` (macOS / Linux), and run `install.ps1` / `install.sh` once to verify Python `mcp` & initialize `.env`.

**Option B — Windows (PowerShell via Git):**
```powershell
git clone https://github.com/ye-mint/zero-g-offload.git
cd zero-g-offload
powershell -ExecutionPolicy Bypass -File ./install.ps1
```

**macOS / Linux (Bash):**
```bash
git clone https://github.com/ye-mint/zero-g-offload.git
cd zero-g-offload
chmod +x ./install.sh && ./install.sh
```

> **Beginner Tip**: You can also hand [`AGENT.md`](AGENT.md) directly to Antigravity, Claude Code, Codex, or Cursor and say: *"Read `AGENT.md` and install Zero-G Offload for me."*

### 2. Configure API Key & Preferences (`.env` + `config/settings.jsonc`)

Edit the generated `.env` file in your installed directory (`$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/.env` by default) and add a key for your chosen provider (copied from [`.env.example`](.env.example)):

```env
DEEPSEEK_API_KEY=sk-your-key-here
```

Optionally tune UI language (`zh-CN` / `zh-TW` / `en-US`), daily quota mode, or context-load threshold in [`config/settings.jsonc`](config/settings.jsonc) while offline—or adjust them live inside the dashboard.

### 3. Verify Environment & Run Your First Offloaded Task

```powershell
# 1) Check active provider, .env credential status, and policy limits
python scripts/zero_g_offload.py doctor

# 2) Run a minimal read-only subagent task to verify end-to-end execution + telemetry
python scripts/zero_g_offload.py run --workdir . --role researcher --task "Summarize this repository structure in 3 bullets"

# 3) Inspect accumulated token usage and dual-currency cost
python scripts/zero_g_offload.py usage

# 4) Validate policy/quota/provider readiness without spending tokens (--dry-run), or fan out via batch
python scripts/zero_g_offload.py run --workdir . --role researcher --task "Summarize repo" --dry-run
python scripts/zero_g_offload.py batch --spec batch.json --max-workers 3 --progress --fallback-provider ollama
python scripts/zero_g_offload.py import-logs --logs-dir .zero-g-logs
python scripts/zero_g_offload.py gc --workdir . --max-age-days 30 --dry-run
```

Inside MCP-enabled hosts (such as Antigravity), invoke `open_dashboard` (or click **Zero-G Offload**) to open the visual Control Panel, or call `get_offload_status` / `get_usage_summary` for compact JSON preflight and usage metrics. OpenAI-compatible HTTP providers (including Ollama) now feature both **stateful multi-turn sessions** (`run` + `resume`) with cache-friendly system prompts and a **mode-sandboxed tool-use loop** (`list_dir`, `read_file`, `grep_search`, plus `write_file`, `replace_in_file`, `run_command` in writable modes) with automatic fallback for non-tool endpoints. Non-resume runs support automatic failover via `fallback_provider`, and roles (`coder`, `researcher`, `tester`, `refactorer`) can be routed independently via `role_providers` / `providers --bind-role`.

CLI operations work headless without opening the panel:

```powershell
python scripts/zero_g_offload.py providers --activate deepseek-harness --set-fallback ollama --bind-role researcher=ollama
python scripts/zero_g_offload.py policy --preset balanced --limit-mode cost --daily-cost 50
python scripts/zero_g_offload.py pricing --set-model my-custom-model --input-price 0.5 --output-price 2.0 --currency USD
```

---

## Policy & Configuration Guide

### When Should Tasks Be Offloaded?

| Offload to Subagent (`run` / `resume`) | Keep on Primary Agent |
| :--- | :--- |
| Current primary context load reaches **`context_load_threshold_pct`** (default `60%`) | Quick Q&A, architecture discussion, or code review |
| Estimated edits exceed **`min_lines_threshold`** (`80`) or **`min_files_threshold`** (`2`) | Tiny single-file edits (`<= 20` lines) when context load is low |
| Multi-step compile / test / fix loops (`>= min_steps_threshold`, default `4`) | Handling secrets (`.env`), irreversible OS actions, or cross-workspace rule edits |
| Large directory read-only surveys (`--role researcher`) | Any request where the user explicitly asks you to work directly |

### Key Fields in `config/settings.jsonc`

- **`ui.language`**: `"zh-CN"` | `"zh-TW"` | `"en-US"`
- **`ui.display_currency`**: `"CNY"` | `"USD"` (also switchable via a single click on Card 1)
- **`ui.show_call_details`**: `false` by default to keep dashboard payloads compact
- **`ui.debug_mode`**: `false` by default; when `true`, writes credential-redacted diagnostics to `data/debug.log`
- **`policy.enabled`**: Master plugin switch (`true` / `false`)
- **`policy.context_load_threshold_pct`**: `0`–`100` (`60` default in Balanced); triggers proactive delegation when primary context grows heavy (`0` disables)
- **`policy.daily_limit_mode`**: `"cost"` or `"tokens"` — only the active mode is enforced and counted in remaining quota; toggling between them in the Custom Policy modal auto-converts the limit using the active model's price
- **`policy.allowed_modes`**: Sandbox presets allowed for subagents (`"read-only"`, `"workspace-write"`, `"danger-full-access"`)

---

## Architecture & Multi-Framework Compatibility

```mermaid
flowchart LR
    Host["Primary Host Agent<br/>(Antigravity / Claude Code / Codex / Zed ACP)"]
    Rules["Policy & Context Governor<br/>(config/settings.jsonc + rules/AGENTS.md)"]
    MCP["MCP App Server<br/>(mcp_server/server.py)"]
    ACP["ACP JSON-RPC 2.0 Server<br/>(acp_server/server.py)"]
    CLI["Unified CLI<br/>(scripts/zero_g_offload.py)"]
    Adapters["SubagentAdapter Registry<br/>(dsh | openai_compat | claude_code | codex_cli | generic_cli)"]
    Pricing["Pricing & FX Sync<br/>(zero_g_offload/pricing.py + data/usage_history.jsonl)"]

    Host --> Rules
    Host -->|MCP / UI| MCP
    Host -->|ACP stdio| ACP
    Host -->|Subprocess JSON| CLI
    MCP --> Pricing
    ACP --> Adapters
    CLI --> Adapters
    Adapters --> Pricing
```

| Host / Ecosystem | Transport | Setup Snippet / Command |
| :--- | :--- | :--- |
| **Antigravity** | Built-in MCP Plugin (`mcp_config.json`) | Auto-mounted under `$env:USERPROFILE/.gemini/config/plugins/zero-g-offload` as `zero-g-offload_monitor` |
| **Claude Code** | MCP (`stdio`) | Add `mcp_server/server.py` to `.mcp.json` or `~/.claude.json` |
| **OpenAI Codex** | MCP (`stdio`) | Add `[mcp_servers.zero_g_offload]` to `~/.codex/config.toml` |
| **Zed / JetBrains / ACP Hosts** | ACP (`JSON-RPC 2.0 stdio`) | Point `agent_servers` to `acp_server/server.py` (supports `session/load`, `session/cancel`, `zero_g/providers`, `zero_g/preflight`) |
| **DeepSeek Harness / WorkBuddy / Scripts** | Unified CLI (`JSON stdout`) | Run `python scripts/zero_g_offload.py ...` |

Generate ready-to-paste host snippets anytime:

```powershell
python scripts/zero_g_offload.py export-mcp-config --host all
```

---

## Interactive Dashboard

- **4 Aligned KPI Cards**: Today's cost/tokens (with single-click `CNY` / `USD` toggle chip), live readiness + active model (`No API Configured` when unconfigured), remaining daily quota (tracks active `daily_limit_mode` + preset), and cumulative subagent tokens + estimated primary token savings %.
- **Unified Activity Heatmaps**: Month column headers on Daily view (`Jan` / `1月`), `mm/dd-mm/dd` date ranges on Weekly view, `yy/mm` Monthly tiles, and 2-decimal pricing throughout.
- **Model Management & Custom Policy Modal**: Activate or edit 15 verified vendor presets or custom OpenAI-compatible/CLI endpoints, switch between **Autonomous Primary Agent** and **Custom Thresholds** modes, tune call duration & idle no-output circuit breakers, and pick from 4 sandbox permission options alongside auto-converting daily caps.
- **Compact Settings (`⚙`)**: Plugin switch, `zh-CN` / `zh-TW` / `en-US` selector, auto-refresh timer, per-call detail toggle, and a single-row toolbar for **DEBUG Log**, **Config File**, and **Environment Test**.

---

## Repository Structure

```text
zero-g-offload/
├── plugin.json                 # Antigravity plugin manifest
├── mcp_config.json             # Built-in MCP server registration
├── install.ps1                 # Windows one-click installer
├── install.sh                  # macOS/Linux POSIX installer
├── uninstall.ps1               # Windows one-click uninstaller (supports -KeepData)
├── uninstall.sh                # macOS/Linux POSIX uninstaller (supports --keep-data)
├── AGENT.md                    # Agent-readable automated installation runbook
├── README.md                   # English documentation
├── README.zh_CN.md             # Simplified Chinese documentation
├── LICENSE                     # MIT License
├── .env.example                # Template for API credentials (.env is git-ignored)
├── config/
│   ├── settings.jsonc          # Unified commented JSONC settings (synced with policy.json)
│   ├── policy.json             # Active delegation thresholds & circuit breakers
│   ├── providers.json          # Configured API/CLI providers & active selection
│   ├── pricing.json            # Cached FX rate & per-1M token model pricing
│   ├── defaults.json           # Runtime defaults
│   └── roles.json              # Subagent role definitions (coder, researcher, etc.)
├── zero_g_offload/             # Core Python package (config, adapters, pricing, telemetry, debug_log, cli)
├── mcp_server/server.py        # FastMCP App server serving dashboard + tools
├── acp_server/server.py        # Zero-dependency ACP JSON-RPC 2.0 stdio bridge
├── scripts/
│   └── zero_g_offload.py       # Unified CLI entrypoint
├── rules/AGENTS.md             # Primary-agent offloading rules
├── skills/zero-g-offload/      # Built-in skill instructions (SKILL.md)
├── ui/                         # Prebuilt single-file MCP App UI (ui/dist/dashboard.html)
└── tests/test_framework.py     # Unit & integration test suite
```

---

## Development, Testing & Uninstall

```powershell
# Rebuild single-file dashboard HTML (only needed after editing ui/src/* or ui/template.html)
cd ui
npm install
node build.mjs
cd ..

# Run full unit & integration test suite
python -m unittest discover -s tests -v

# One-click uninstall (add -KeepData on Windows or --keep-data on POSIX to preserve .env and data/)
powershell -ExecutionPolicy Bypass -File ./uninstall.ps1
# Or on macOS / Linux:
# ./uninstall.sh --keep-data
```

---

## Security, Limitations & License

- **Security**: API keys are stored solely in your local `.env` file (git-ignored) and redacted (`***REDACTED***`) in `data/debug.log`; never exposed in MCP/ACP/CLI responses.
- **Limitations**: Automatic context-load estimation (`context_load_threshold_pct`) relies on the host agent respecting [`rules/AGENTS.md`](rules/AGENTS.md) when evaluating prompt weight; live exchange rate & catalog sync falls back gracefully to `6.7` CNY/USD and built-in pricing when offline; local Ollama providers record zero monetary cost while tracking token throughput.
- **License**: Released under the [MIT License](LICENSE). Built on top of MCP (`modelcontextprotocol`) and ACP JSON-RPC 2.0 standards.
