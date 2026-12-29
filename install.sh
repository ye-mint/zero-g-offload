#!/usr/bin/env bash
set -euo pipefail

TARGET_DIR="${HOME}/.gemini/config/plugins/zero-g-offload"
API_KEY=""
SKIP_UI_BUILD="0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-dir)
      TARGET_DIR="$2"
      shift 2
      ;;
    --api-key)
      API_KEY="$2"
      shift 2
      ;;
    --skip-ui-build)
      SKIP_UI_BUILD="1"
      shift
      ;;
    -h|--help)
      cat <<'EOF'
Usage: ./install.sh [--target-dir <path>] [--api-key <key>] [--skip-ui-build]
EOF
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "=== Zero-G Offload Installer (POSIX) ==="

PYTHON_BIN=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    PYTHON_BIN="$cand"
    break
  fi
done
if [[ -z "$PYTHON_BIN" ]]; then
  echo "Error: Python 3.10+ was not found in PATH." >&2
  exit 1
fi

"$PYTHON_BIN" -c "import sys; assert sys.version_info >= (3, 10), f'Python 3.10+ required, found {sys.version}'"
echo "[1/5] Python detected: $("$PYTHON_BIN" --version) ($(command -v "$PYTHON_BIN"))"

echo "[2/5] Checking Python 'mcp' dependency..."
if ! "$PYTHON_BIN" -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('mcp') else 1)"; then
  echo "      Installing 'mcp' via pip..."
  "$PYTHON_BIN" -m pip install --quiet --upgrade mcp
else
  echo "      'mcp' package already installed."
fi

mkdir -p "$TARGET_DIR"
RESOLVED_SRC="$(cd "$SOURCE_DIR" && pwd -P)"
RESOLVED_DST="$(cd "$TARGET_DIR" && pwd -P)"

if [[ "$RESOLVED_SRC" == "$RESOLVED_DST" ]]; then
  echo "[3/5] Installing in-place at $RESOLVED_DST"
else
  echo "[3/5] Installing files to $RESOLVED_DST..."
  if command -v rsync >/dev/null 2>&1; then
    rsync -a \
      --exclude='.git' \
      --exclude='__pycache__' \
      --exclude='.pytest_cache' \
      --exclude='data' \
      --exclude='ui/node_modules' \
      --exclude='.env' \
      --exclude='*.log' \
      "$RESOLVED_SRC/" "$RESOLVED_DST/"
  else
    tar -C "$RESOLVED_SRC" \
      --exclude='.git' \
      --exclude='__pycache__' \
      --exclude='.pytest_cache' \
      --exclude='data' \
      --exclude='ui/node_modules' \
      --exclude='.env' \
      --exclude='*.log' \
      -cf - . | tar -C "$RESOLVED_DST" -xf -
  fi
fi

ENV_PATH="$RESOLVED_DST/.env"
if [[ ! -f "$ENV_PATH" ]]; then
  if [[ -f "$RESOLVED_DST/.env.example" ]]; then
    cp "$RESOLVED_DST/.env.example" "$ENV_PATH"
  else
    printf 'DEEPSEEK_API_KEY=\n' > "$ENV_PATH"
  fi
fi

if [[ -n "${API_KEY// /}" ]]; then
  "$PYTHON_BIN" -c '
import pathlib, sys
env_path = pathlib.Path(sys.argv[1])
key_val = sys.argv[2].strip().replace("\r", "").replace("\n", "")
lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
out, updated = [], False
for line in lines:
    if line.strip().startswith("DEEPSEEK_API_KEY") and "=" in line:
        out.append(f"DEEPSEEK_API_KEY={key_val}")
        updated = True
    else:
        out.append(line)
if not updated:
    out.append(f"DEEPSEEK_API_KEY={key_val}")
env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
' "$ENV_PATH" "$API_KEY"
  chmod 600 "$ENV_PATH" || true
  echo "[4/5] Saved API key to .env (masked)."
else
  echo "[4/5] .env ready at $ENV_PATH"
fi

DIST_HTML="$RESOLVED_DST/ui/dist/dashboard.html"
if [[ "$SKIP_UI_BUILD" == "0" && ! -f "$DIST_HTML" ]] && command -v npm >/dev/null 2>&1; then
  (cd "$RESOLVED_DST/ui" && npm install --no-audit --no-fund && node build.mjs)
fi

echo "[5/5] Running Zero-G Offload environment check..."
"$PYTHON_BIN" "$RESOLVED_DST/scripts/zero_g_offload.py" doctor || true
echo ""
echo "Installation complete!"
echo " - Plugin path : $RESOLVED_DST"
echo " - Config file : $RESOLVED_DST/config/settings.jsonc"
echo " - To connect Codex, run the following command"
echo "   $PYTHON_BIN \"$RESOLVED_DST/scripts/install_codex.py\""
echo " - To export MCP/ACP snippets for other clients, run"
echo "   $PYTHON_BIN \"$RESOLVED_DST/scripts/zero_g_offload.py\" export-mcp-config --host all"
