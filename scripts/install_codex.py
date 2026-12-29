#!/usr/bin/env python3
"""Register this installation as a local Codex plugin without copying secrets or runtime data."""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if not sys.path or sys.path[0] != str(ROOT):
    sys.path.insert(0, str(ROOT))

from zero_g_offload import __version__  # noqa: E402
from zero_g_offload.io_utils import atomic_write_text, file_lock  # noqa: E402
from zero_g_offload.providers import codex_server_config  # noqa: E402

NAME = "zero-g-offload"
MARKET = "zero-g-local"
PLUGIN_ID = f"{NAME}@{MARKET}"
SERVER = "zero_g_offload"
MARKET_ROOT = ROOT / "data" / "codex-marketplace"
PLUGIN_DIR = Path("plugins") / NAME


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def marketplace_files() -> dict[Path, str]:
    """Allowlist the small set of files Codex will cache. The Python code stays in place."""
    server = codex_server_config()
    marketplace = {
        "name": MARKET,
        "interface": {"displayName": "Zero-G Local"},
        "plugins": [{
            "name": NAME,
            "source": {"source": "local", "path": f"./{PLUGIN_DIR.as_posix()}"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Productivity",
        }],
    }
    manifest = {
        "name": NAME,
        "version": __version__,
        "description": "Check provider readiness, inspect usage and delegate tasks with Zero-G Offload.",
        "skills": "./skills/",
        "mcpServers": "./.mcp.json",
        "interface": {
            "displayName": "Zero-G Offload",
            "shortDescription": "Check quotas and route coding tasks to your configured provider.",
            "defaultPrompt": [
                "Check Zero-G Offload readiness and the remaining quota without running a model.",
                "Show today's Zero-G Offload usage and estimated cost.",
            ],
        },
    }
    skill_path = Path("skills") / NAME / "SKILL.md"
    skill = (ROOT / skill_path).read_text(encoding="utf-8")
    skill += (
        "\n## Local Codex installation\n\n"
        f"Use the interpreter {server['command']!r} and the absolute CLI path "
        f"{(ROOT / 'scripts/zero_g_offload.py').as_posix()!r} in place of the relative examples. "
        "Keep the target repository as the workdir.\n"
    )
    return {
        Path(".agents/plugins/marketplace.json"): _json(marketplace),
        PLUGIN_DIR / ".codex-plugin/plugin.json": _json(manifest),
        PLUGIN_DIR / ".mcp.json": _json({"mcpServers": {SERVER: server}}),
        PLUGIN_DIR / skill_path: skill,
    }


def write_marketplace(directory: Path) -> None:
    files = marketplace_files()
    # Codex copies the entire plugin folder. Never let unrelated local files travel with it.
    if directory.is_symlink() or directory.resolve().parent != directory.parent.resolve():
        raise ValueError(f"Expected a local marketplace directory: {directory}")
    for entry in directory.rglob("*"):
        if entry.is_symlink() or not entry.resolve().is_relative_to(directory.resolve()):
            raise ValueError(f"Unexpected link in generated marketplace: {entry}")
        if not entry.is_dir() and entry.relative_to(directory) not in files:
            raise ValueError(f"Unexpected file in generated marketplace: {entry}")
    for relative, text in files.items():
        atomic_write_text(directory / relative, text)


def codex(*args: str) -> Any:
    binary = shutil.which("codex")
    if not binary:
        raise RuntimeError("Install Codex CLI with plugin support and put codex on PATH.")
    result = subprocess.run(
        [binary, *args, "--json"], capture_output=True, encoding="utf-8", errors="replace", timeout=60
    )
    if result.returncode:
        # stdout may contain MCP environment variables. Do not echo it on error.
        raise RuntimeError(f"Codex command failed. Check 'codex {' '.join(args)}' (exit {result.returncode}).")
    return json.loads(result.stdout)


def check_installation() -> dict[str, Any]:
    installed = codex("plugin", "list", "--marketplace", MARKET)["installed"]
    plugin = next((item for item in installed if item["pluginId"] == PLUGIN_ID), None)
    if not plugin or not plugin["enabled"] or plugin["version"] != __version__:
        raise RuntimeError(f"Expected enabled plugin {PLUGIN_ID} at version {__version__}.")
    server = codex("mcp", "get", SERVER)
    transport = server.get("transport", {})
    if not server["enabled"] or any(transport.get(k) != v for k, v in codex_server_config().items()):
        raise RuntimeError(f"Check the {SERVER} registration. Codex should use this installation's Python and server.")
    return {"plugin": PLUGIN_ID, "version": __version__, "enabled": True, "server": SERVER, "root": str(ROOT)}


def install() -> None:
    if importlib.util.find_spec("mcp") is None:
        raise RuntimeError("Install the MCP SDK with this Python interpreter: python -m pip install mcp")
    if not (ROOT / "mcp_server/server.py").is_file():
        raise RuntimeError("Missing mcp_server/server.py. Run from a complete Zero-G Offload installation.")
    markets = codex("plugin", "marketplace", "list")["marketplaces"]
    existing = next((m for m in markets if m["name"] == MARKET), None)
    if existing and Path(existing["root"]).resolve() != MARKET_ROOT.resolve():
        raise RuntimeError(f"Marketplace {MARKET} already belongs to another installation. Check codex plugin marketplace list.")
    servers = codex("mcp", "list")
    if any(s["name"] == SERVER for s in servers):
        installed = codex("plugin", "list", "--marketplace", MARKET)["installed"] if existing else []
        if not any(p["pluginId"] == PLUGIN_ID for p in installed):
            raise RuntimeError(f"Existing MCP server {SERVER} found. Keep it or remove the manual entry before installing.")
    write_marketplace(MARKET_ROOT)
    if not existing:
        codex("plugin", "marketplace", "add", str(MARKET_ROOT))
    codex("plugin", "add", PLUGIN_ID)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify Codex registration without reinstalling.")
    args = parser.parse_args()
    try:
        if not args.check:
            with file_lock(MARKET_ROOT):
                install()
        print(_json(check_installation()), end="")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f"Zero-G Offload: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
