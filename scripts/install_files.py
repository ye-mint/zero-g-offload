#!/usr/bin/env python3
"""Install the runtime files or upgrade an existing shared installation."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not sys.path or sys.path[0] != str(ROOT):
    sys.path.insert(0, str(ROOT))

from scripts.package_plugin import collect_release_files  # noqa: E402
from zero_g_offload.io_utils import atomic_write_text  # noqa: E402
from zero_g_offload.providers import antigravity_server_config  # noqa: E402


def install_files(target: Path, source: Path = ROOT) -> None:
    target = target.expanduser().resolve()
    source = source.resolve()
    # GUI hosts may not inherit the terminal PATH or its virtual environment.
    manifest = target / "mcp_config.json"
    monitor = antigravity_server_config()
    current = json.loads(manifest.read_text(encoding="utf-8-sig")) if manifest.exists() else {}
    previous = current.get("mcpServers", {}).get("monitor", {})

    if target != source:
        for src, rel in collect_release_files(source):
            dest = target / rel
            if rel == "mcp_config.json" or (rel.startswith("config/") and dest.exists()):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)

    if previous == monitor:
        return
    if previous and previous != {"command": "python", "args": monitor["args"]}:
        print("Keeping a custom monitor entry. Verify its Python path in mcp_config.json.")
        return
    if manifest.exists() and (target / ".git").exists():
        print("Keeping the source checkout's monitor entry. Ensure python is on Antigravity's PATH.")
        return
    current.setdefault("mcpServers", {})["monitor"] = monitor
    atomic_write_text(manifest, json.dumps(current, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    destination = parser.parse_args().target
    install_files(destination)
    print(f"Plugin files installed in {destination.expanduser().resolve()}")
