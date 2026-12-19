# AGENT.md — Automated Installation Guide for AI Agents

> If a user asks you to install **Zero-G Offload**, follow these exact steps. This file is designed so any coding agent (Antigravity, Claude Code, Codex, Cursor, etc.) can complete setup reliably for a beginner user.

## Safety Rules for the Installing Agent

1. **NEVER read, print, log, or echo secret API key values** in your terminal output or chat replies.
2. Always preserve existing `.env` and `data/` files if upgrading an existing installation.
3. Ask the user for their API key only if `.env` does not already contain a non-empty key (or instruct them to fill it in the Dashboard UI after install).

## Step 1: Verify Prerequisites

Run:
```powershell
python --version
python -c "import mcp; print('mcp ok')"
```
If `mcp` is missing, install it:
```powershell
python -m pip install --upgrade mcp
```

## Step 2: Run the One-Click Installer

From the repository root, run the installer matching your OS:

**Windows (PowerShell):**
```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```
*(Target default: `$env:USERPROFILE\.gemini\config\plugins\zero-g-offload`)*

**macOS / Linux (Bash):**
```bash
chmod +x ./install.sh && ./install.sh
```
*(Target default: `$HOME/.gemini/config/plugins/zero-g-offload`)*

If the user provided an API key and wants it written automatically during setup (still never echo it back):
- Write `DEEPSEEK_API_KEY=<value>` (or the corresponding vendor env var such as `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`) into `<TargetDir>/.env`.

## Step 3: Register with Your Host Framework

Pick the block matching the host you are running inside:

- **Antigravity**:
  - Already auto-discovered at `%USERPROFILE%\.gemini\config\plugins\zero-g-offload\`.
  - If Antigravity is currently running, refresh plugins/MCP (`subagent` server name: `zero-g-offload_monitor`).
- **Claude Code / Generic MCP Host**:
  - Run `python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" export-mcp-config --host claude-code` and merge the returned `mcpServers` JSON into `.mcp.json` or `~/.claude.json`.
- **OpenAI Codex**:
  - Run `python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" export-mcp-config --host codex` and append the returned TOML block to `~/.codex/config.toml`.
- **Zed / JetBrains / ACP Hosts**:
  - Run `python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" export-mcp-config --host acp` and add the `agent_servers` entry (`acp_server/server.py`).

## Step 4: Verify Installation

Run both verification checks:
```powershell
python "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/scripts/zero_g_offload.py" doctor
python -m unittest discover -s "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload/tests" -v
```

When complete, tell the user:
1. Installation path (`<TargetDir>`).
2. Whether `doctor` reported `"ready": true` or if they just need to open the **Zero-G Offload** dashboard (`open_dashboard`) and paste their API key inside **Model Management**.
3. How to open **Settings (`⚙`)** to switch UI language (`zh-CN` / `zh-TW` / `en-US`) or customize **Context Load Trigger %** (`context_load_threshold_pct`).
