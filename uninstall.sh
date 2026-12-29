#!/usr/bin/env bash
set -euo pipefail

TARGET_DIR="${HOME}/.gemini/config/plugins/zero-g-offload"
KEEP_DATA="0"
FORCE="0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-dir)
      TARGET_DIR="$2"
      shift 2
      ;;
    --keep-data)
      KEEP_DATA="1"
      shift
      ;;
    --force|-y)
      FORCE="1"
      shift
      ;;
    -h|--help)
      cat <<'EOF'
Usage: ./uninstall.sh [--target-dir <path>] [--keep-data] [--force]
EOF
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -z "${TARGET_DIR// /}" || "$TARGET_DIR" == "/" || "$TARGET_DIR" == "$HOME" ]]; then
  echo "Refusing to uninstall from unsafe path: $TARGET_DIR" >&2
  exit 1
fi

echo "=== Zero-G Offload Uninstaller (POSIX) ==="
if [[ ! -d "$TARGET_DIR" ]]; then
  echo "Plugin directory not found (nothing to remove): $TARGET_DIR"
  exit 0
fi

if [[ "$FORCE" != "1" ]]; then
  note="(including .env and data/)"
  if [[ "$KEEP_DATA" == "1" ]]; then
    note="(preserving .env and data/)"
  fi
  read -r -p "Remove Zero-G Offload from '$TARGET_DIR' $note? [y/N] " reply
  case "$reply" in
    y|Y|yes|YES) ;;
    *)
      echo "Uninstall cancelled."
      exit 0
      ;;
  esac
fi

if [[ "$KEEP_DATA" == "1" ]]; then
  echo "[1/2] Removing plugin files while preserving .env and data/..."
  find "$TARGET_DIR" -mindepth 1 -maxdepth 1 ! -name '.env' ! -name 'data' -exec rm -rf {} +
  echo "Uninstalled plugin code cleanly. Preserved .env and data/ at: $TARGET_DIR"
else
  echo "[1/2] Removing plugin directory: $TARGET_DIR"
  rm -rf "$TARGET_DIR"
  echo "Zero-G Offload completely removed from: $TARGET_DIR"
fi

echo "[2/2] For the Codex plugin, run 'codex plugin remove zero-g-offload@zero-g-local' and 'codex plugin marketplace remove zero-g-local'."
echo "For manual Codex MCP setup, run 'codex mcp remove zero_g_offload'. Remove any other client registrations separately."
