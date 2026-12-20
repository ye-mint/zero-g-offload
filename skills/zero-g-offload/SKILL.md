---
name: zero-g-offload
description: >-
  Lift heavy coding weight off your primary agent. Offload multi-file changes,
  refactoring, research, and test-fix loops to customizable subagents over MCP,
  ACP, or CLI (DeepSeek Harness, OpenAI-compatible APIs, Claude Code, Codex,
  Ollama, or custom CLIs) with context-load-aware delegation, real-time
  monitoring, dual-currency cost accounting, and policy controls.
---

# Zero-G Offload (`zero-g-offload`)

## 1. Core Entrypoints

- **Interactive Dashboard (MCP App)**: Invoke `open_dashboard` (or open **Zero-G Offload** from the sidebar / `+` menu):
  - **KPI Cards & Currency Toggle**: Today cost/tokens with inline `CNY`/`USD` chip toggle, live ready status & active model, remaining daily quota (cost or tokens), and cumulative subagent tokens + estimated primary savings %.
  - **Activity Monitor & Conversation Usage**: 5-dimension tracking with month-annotated calendar heatmap, `mm/dd-mm/dd` week ranges, 2-decimal pricing, and optional per-call details.
  - **Model Management & Policy Config**: 15 verified vendor presets + custom API modal, 3 policy presets, and Custom Policy modal with `context_load_threshold_pct` and automatic Token/Cost conversion.
  - **Settings (`⚙`)**: Plugin master switch, `zh-CN` / `zh-TW` / `en-US` language switch, auto-refresh interval, per-call detail toggle, sanitized `DEBUG` diagnostic log (`data/debug.log`), config editor, and Environment Test.
- **Compact LLM-Visible MCP Tools**: Call `get_offload_status` (preflight readiness, active provider, remaining quota, and mode checks) or `get_usage_summary` (today / week / month / all-time cost & token breakdown) without loading full dashboard HTML.
- **ACP JSON-RPC Server (Zed / JetBrains / ACP hosts)**:
  `$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/acp_server/server.py`
- **Unified CLI Entrypoint**:
  `$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py`

## 2. Common CLI Commands

```powershell
# Environment, provider, and policy check
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" doctor

# List providers / pricing / 5-dimension usage & cost
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" providers
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" pricing --sync
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" usage

# Export MCP & ACP host configs for external agents
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" export-mcp-config --host all

# Delegate & resume tasks (always prefer --output-file / --save-message-to instead of shell redirection)
# Keep each subagent task focused on 3-5 files / <=15 steps; independent modules can run in parallel.
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" run `
  --workdir "<workdir>" --task-name "<task-name>" --role coder --task-file "<task_spec.md>" `
  --log-dir "<conv_logs_dir>" --output-file "<result.json>" --save-message-to "<summary.md>" --progress

# Read-only research keeps <source_repo> 100% clean (state & logs go to --log-dir or plugin data dir)
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" run `
  --workdir "<source_repo>" --task-name "<research-task>" --role researcher --mode read-only `
  --log-dir "<conv_logs_dir>" --task-file "<research_spec.md>" --save-message-to "<spec.md>"

python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" resume `
  --workdir "<workdir>" --task-name "<task-name>" --log-dir "<conv_logs_dir>" `
  --task "<incremental instruction>" --output-file "<resume_result.json>"

# Dry-run preflight, parallel batch runner, failover, historical import, and aged log cleanup
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" run --workdir "<workdir>" --role researcher --task "Check readiness" --dry-run --fallback-provider ollama
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" batch --spec "<batch.json>" --max-workers 3 --progress
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" import-logs --logs-dir "<conv_logs_dir>"
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" gc --workdir "<workdir>" --max-age-days 30 --dry-run

# Headless CLI management for routing, policy, and custom model pricing
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" providers --activate "<id>" --set-fallback "<fallback_id>" --bind-role "researcher=ollama"
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" policy --preset balanced --limit-mode cost --daily-cost 50
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" pricing --set-model "<model>" --input-price 0.5 --output-price 2.0 --currency USD
```
