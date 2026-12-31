# Installing Zero-G Offload for a user

Use the installation directory the user selected. One copy can serve Antigravity, MCP clients, ACP editors and Codex. Point each requested client at that copy to share routing, limits and the usage ledger. The default Antigravity folder is `~/.gemini/config/plugins/zero-g-offload`.

## Prepare the installation

- Preserve existing `.env`, `config/`, and `data/` files. Keep API keys out of terminal output, prompts, commits and archives. Ask the user to configure a missing key locally in the dashboard or environment.
- Use the complete `zero-g-offload-v3.4.4c-compat.zip` or the matching source. The original `-plugin.zip` predates the ACP response and settings export fixes. Extract upgrades separately. To update a standalone installation, run `python scripts/install_files.py "/absolute/path/to/existing/zero-g-offload"` from the new folder.
- Use Python 3.10 or later. Substitute `python3` where appropriate. For MCP or Codex check `python -c "import mcp"` and run `python -m pip install mcp` if needed. ACP and CLI users can skip the MCP dependency.
- Run subsequent commands from the actual installation folder. Do not reinstall a working copy just to register another host.

## Register the requested host

### Antigravity

Run `powershell -ExecutionPolicy Bypass -File .\install.ps1` on Windows or `bash ./install.sh` on macOS or Linux. The installer preserves existing configuration files and adds missing defaults. Enable the plugin and restart **monitor** in the MCP tab after an upgrade when idle. Check the interpreter path in `mcp_config.json` if the user has a custom monitor entry.

### MCP clients

Run `python scripts/zero_g_offload.py export-mcp-config --host mcp --config-only`. Merge only the `zero-g-offload` entry into the client's `mcpServers`. For other schemas, use the exported `command` and `args`. Use MCP to inspect status and usage. A client that supports MCP Apps can also open the dashboard. Run tasks through the CLI or ACP.

### ACP clients

Run `python scripts/zero_g_offload.py export-mcp-config --host acp --config-only` to get a local stdio command. For Zed use `--host zed` and merge the custom agent into `agent_servers` in Zed settings. For JetBrains use `--host jetbrains` and merge into `~/.jetbrains/acp.json`. Generate snippets on the target computer. Never replace the user's other agents.

An ACP v1 client receives text via `session/update` before the prompt response. A session can resume in its original working directory without replaying history. A real prompt can write to the workspace and incur charges. Use a dry run to check setup.

### Codex

Use a Codex CLI with `codex plugin` support.

```sh
python scripts/install_codex.py
python scripts/install_codex.py --check
```

The local plugin is `zero-g-offload@zero-g-local`. It registers the skill and the `zero_g_offload` MCP service. Rerun the installer after upgrading or switching interpreters. If the script reports an existing manual service or another marketplace, inspect that configuration and preserve the user's registrations.

For MCP-only setups, `python scripts/zero_g_offload.py export-mcp-config --host codex --config-only` prints TOML. Merge it into `~/.codex/config.toml` only when the same service is absent. Avoid registering the same service twice.

## Verify

```sh
python scripts/zero_g_offload.py doctor
python scripts/zero_g_offload.py run --workdir . --role researcher --mode read-only --task "Verify routing" --dry-run
```

From a source checkout, run `python -m unittest discover -s tests -v`. In a new host session, check `get_offload_status` and `get_usage_summary`. Hosts supporting MCP Apps can also use `open_dashboard`. A live model request may incur charges and is unnecessary for a registration check.

Report the installation path, host registration, provider readiness, and any outstanding configuration. In the dashboard, **Model Management** configures providers and **Settings** controls language and refresh behavior. Thresholds are in the custom policy dialog.
