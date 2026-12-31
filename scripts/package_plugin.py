#!/usr/bin/env python3
"""Build a self-contained, ready-to-install Zero-G Offload plugin release zip.

Includes the prebuilt MCP App UI (`ui/dist/dashboard.html`) so end users do not
need Node.js/npm, while strictly excluding secrets (`.env`), runtime telemetry
(`data/`), git metadata, `node_modules`, test caches, and temporary lock files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import stat
import sys
import zipfile
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from zero_g_offload import __version__  # noqa: E402

ARCHIVE_TOP_DIR = "zero-g-offload"

REQUIRED_FILES: tuple[str, ...] = (
    "plugin.json",
    "mcp_config.json",
    "install.ps1",
    "install.sh",
    "uninstall.ps1",
    "uninstall.sh",
    ".env.example",
    "LICENSE",
    "README.md",
    "README.zh_CN.md",
    "CHANGELOG.md",
    "AGENT.md",
    "mcp_server/server.py",
    "acp_server/server.py",
    "scripts/zero_g_offload.py",
    "scripts/install_files.py",
    "scripts/package_plugin.py",
    "scripts/install_codex.py",
    "skills/zero-g-offload/SKILL.md",
    "ui/dist/dashboard.html",
)

INCLUDED_DIRS: tuple[str, ...] = (
    "assets",
    "config",
    "rules",
    "skills",
    "scripts",
    "zero_g_offload",
    "mcp_server",
    "acp_server",
)

ROOT_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        "dist",
        "data",
        "tests",
        ".git",
        ".github",
    }
)

EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".github",
        "__pycache__",
        ".pytest_cache",
        "node_modules",
        "data",
        ".zero-g-logs",
    }
)

EXCLUDED_SUFFIXES: tuple[str, ...] = (
    ".pyc",
    ".pyo",
    ".pyd",
    ".lock",
    ".tmp",
    ".log",
)


def _is_forbidden_rel_path(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    name = parts[-1]
    if parts[0] in ROOT_EXCLUDED_DIRS:
        return True
    if any(part in EXCLUDED_DIR_NAMES for part in parts[:-1]):
        return True
    if name == ".zero-g-state.json":
        return True
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    if name.startswith(".") and name.endswith(".tmp"):
        return True
    if any(name.endswith(sfx) for sfx in EXCLUDED_SUFFIXES):
        return True
    return False


def collect_release_files(root: Path = PLUGIN_ROOT) -> list[tuple[Path, str]]:
    """Return sorted `(source_path, rel_posix_path)` pairs for the plugin bundle."""
    collected: dict[str, Path] = {}

    for rel in REQUIRED_FILES:
        src = root / rel
        if not src.is_file():
            raise FileNotFoundError(
                f"Required release file is missing: {rel} (expected at {src})"
            )
        collected[rel] = src

    dashboard_size = (root / "ui/dist/dashboard.html").stat().st_size
    if dashboard_size < 50_000:
        raise RuntimeError(
            f"ui/dist/dashboard.html looks incomplete ({dashboard_size} bytes); rebuild UI first."
        )

    for dir_name in INCLUDED_DIRS:
        base_dir = root / dir_name
        if not base_dir.is_dir():
            raise FileNotFoundError(f"Required plugin directory missing: {dir_name}")
        for item in sorted(base_dir.rglob("*")):
            if not item.is_file():
                continue
            rel_posix = item.relative_to(root).as_posix()
            if _is_forbidden_rel_path(rel_posix):
                continue
            collected[rel_posix] = item

    return [(collected[k], k) for k in sorted(collected)]


def _make_zip_info(arcname: str, is_executable: bool) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=arcname, date_time=(2026, 12, 29, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    mode = 0o755 if is_executable else 0o644
    info.external_attr = (stat.S_IFREG | mode) << 16
    info.create_system = 3  # Unix-compatible permissions metadata
    return info


def audit_plugin_zip(zip_path: Path) -> dict[str, Any]:
    """Verify required runtime files exist and zero secret/cache files leaked."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise RuntimeError(f"Corrupted member inside archive: {bad_member}")
        names = zf.namelist()

    expected_required = {f"{ARCHIVE_TOP_DIR}/{rel}" for rel in REQUIRED_FILES}
    missing = sorted(expected_required - set(names))
    if missing:
        raise RuntimeError(f"Archive is missing required files: {missing}")

    for name in names:
        if not name.startswith(f"{ARCHIVE_TOP_DIR}/"):
            raise RuntimeError(f"Unexpected archive path outside {ARCHIVE_TOP_DIR}/: {name}")
        rel = name[len(ARCHIVE_TOP_DIR) + 1 :]
        if rel and _is_forbidden_rel_path(rel):
            raise RuntimeError(f"Forbidden secret/runtime path leaked into archive: {name}")

    return {"entry_count": len(names), "entries": names}


def build_plugin_bundle(
    *,
    root: Path = PLUGIN_ROOT,
    output_path: Path | None = None,
    version: str = __version__,
) -> dict[str, Any]:
    """Create and audit `zero-g-offload-v<version>-plugin.zip` + `.sha256`."""
    clean_ver = version.lstrip("v")
    if output_path is None:
        output_path = root / "dist" / f"{ARCHIVE_TOP_DIR}-v{clean_ver}-plugin.zip"
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    files = collect_release_files(root)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for src, rel_posix in files:
            arcname = f"{ARCHIVE_TOP_DIR}/{rel_posix}"
            is_exec = rel_posix.endswith(".sh") or rel_posix.startswith("scripts/") or rel_posix in {
                "mcp_server/server.py",
                "acp_server/server.py",
            }
            raw = src.read_bytes()
            if rel_posix.endswith(".sh"):
                raw = raw.replace(b"\r\n", b"\n")
            zf.writestr(_make_zip_info(arcname, is_executable=is_exec), raw)

    audit = audit_plugin_zip(output_path)
    digest = hashlib.sha256(output_path.read_bytes()).hexdigest()
    sha_file = output_path.with_name(f"{output_path.name}.sha256")
    sha_file.write_text(f"{digest}  {output_path.name}\n", encoding="utf-8", newline="\n")

    return {
        "status": "ok",
        "version": clean_ver,
        "archive_root": ARCHIVE_TOP_DIR,
        "zip_path": str(output_path).replace("\\", "/"),
        "sha256_path": str(sha_file).replace("\\", "/"),
        "sha256": digest,
        "file_count": audit["entry_count"],
        "size_bytes": output_path.stat().st_size,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Package Zero-G Offload prebuilt plugin zip.")
    parser.add_argument(
        "--output",
        default="",
        help="Optional explicit output .zip path (defaults to dist/zero-g-offload-v<version>-plugin.zip).",
    )
    parser.add_argument(
        "--version",
        default=__version__,
        help=f"Release version tag label (default: {__version__}).",
    )
    args = parser.parse_args(argv)
    out = Path(args.output) if args.output else None
    result = build_plugin_bundle(output_path=out, version=args.version)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
