---
name: zero-g-offload
description: Check Zero-G Offload provider readiness, quotas and costs, open the dashboard, or run and resume authorized delegated coding and research tasks.
---

# Zero-G Offload

## Status and usage

- Use `get_offload_status` for the active provider, policy, and remaining daily quota. Pass the intended `role` and `mode` to check routing.
- Use `get_usage_summary` for `today`, `this_week`, `this_month`, or `all_time`. These checks do not launch a model.
- Use `open_dashboard` on an MCP Apps host to view the activity chart or edit settings. If the host displays text only, use the two compact tools for status and costs.
- The Codex service is `zero_g_offload`. The Antigravity plugin registers `zero-g-offload_monitor`. Hosts can prefix tool names.

## Delegating a task

Use the CLI for execution. The MCP dashboard itself does not launch a delegated task. Respect the user's choice of provider, scope, permissions and authorization to delegate. A live run can send task data to the selected provider and incur charges. Keep secrets and unrelated files out of prompts and results.

Use the installation's Python and `scripts/zero_g_offload.py` for the examples below. Pass an explicit target directory with `--workdir`. The default Antigravity installation is under `~/.gemini/config/plugins/zero-g-offload`.

```sh
python scripts/zero_g_offload.py doctor
python scripts/zero_g_offload.py run --workdir "<repo>" --role researcher --mode read-only --task "Map the entry points" --dry-run
```

For research, keep `--mode read-only`. Use a writable mode only for authorized edits. A dry run checks policy, routing, and availability without calling a model. If blocked, report the reason and recovery scope. Leave quotas and permissions unchanged unless the user requests a change.

```sh
python scripts/zero_g_offload.py run --workdir "<repo>" --task-name survey --role researcher --mode read-only --task "Map the entry points"
python scripts/zero_g_offload.py resume --workdir "<repo>" --task-name survey --task "Which tests cover them?"
```

- For long instructions, use `--task-file`. Use `--output-file` for JSON and `--save-message-to` for the summary. Keep the same workdir, task name and optional `--log-dir` when resuming.
- For independent authorized tasks, `batch --spec <file> --max-workers 3` accepts a JSON task list. Avoid overlapping writes. Check the returned status, usage and changes before reporting completion.
- Use `providers`, `policy`, `pricing`, `usage` or `export-mcp-config --host all` to inspect local configuration. An explicit `pricing --sync` updates the catalog on disk. Preview cleanup with `gc --workdir "<repo>" --max-age-days 30 --dry-run`.
