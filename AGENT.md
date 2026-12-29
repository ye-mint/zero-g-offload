# Installing Zero-G Offload for a user

Use the installation directory the user selected. If the user already runs Zero-G Offload in Antigravity, connect the same folder to Codex so the two clients share routing, limits, and the usage ledger. An existing installation normally lives at `~/.gemini/config/plugins/zero-g-offload`.

## Prepare the installation

- Preserve existing `.env`, `config/`, and `data/` files. Keep API keys out of terminal output, prompts, commits and archives. Ask the user to configure a missing key locally in the dashboard or environment.
- Run `python --version` and `python -c "import mcp"` with the chosen interpreter. Use Python 3.10 or later. If necessary, run `python -m pip install mcp` in the intended environment. Use `python3` where appropriate.
- For a new Antigravity install, run `powershell -ExecutionPolicy Bypass -File .\install.ps1` on Windows or `bash ./install.sh` on macOS or Linux. For Codex alone, a permanent extracted directory with the prebuilt dashboard is sufficient.
- Run subsequent commands from the actual installation folder. Do not reinstall a working copy just to register another host.

## Register the requested host

### Codex

Use a Codex CLI with `codex plugin` support.

```sh
python scripts/install_codex.py
python scripts/install_codex.py --check
```

The local plugin is `zero-g-offload@zero-g-local`. It registers the skill and the `zero_g_offload` MCP service. Rerun the installer after upgrading or switching interpreters. If the script reports an existing manual service or another marketplace, inspect that configuration and preserve the user's registrations.

For MCP-only setups, `python scripts/zero_g_offload.py export-mcp-config --host codex` returns a JSON object with a `toml` field. Merge the decoded TOML into `~/.codex/config.toml` only when the same service is absent. Avoid registering the same service twice.

### Other clients

- Antigravity loads `mcp_config.json`. Restart the plugin's `monitor` service after an update when it is idle.
- For Claude Code or a standard MCP client, run `python scripts/zero_g_offload.py export-mcp-config --host claude-code` and merge the server entry into the client's configuration.
- For ACP clients, run `python scripts/zero_g_offload.py export-mcp-config --host acp` and use the exported `agent_servers` entry.

## Verify

```sh
python scripts/zero_g_offload.py doctor
python scripts/zero_g_offload.py run --workdir . --role researcher --mode read-only --task "Verify routing" --dry-run
```

From a source checkout, run `python -m unittest discover -s tests -v`. In a new host session, check `get_offload_status` and `get_usage_summary`. Hosts supporting MCP Apps can also use `open_dashboard`. A live model request may incur charges and is unnecessary for a registration check.

Report the installation path, host registration, provider readiness, and any outstanding configuration. In the dashboard, **Model Management** configures providers and **Settings** controls language and refresh behavior. Thresholds are in the custom policy dialog.
