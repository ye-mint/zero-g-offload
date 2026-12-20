"""Sanitized diagnostic debug logger controlled by settings.jsonc ui.debug_mode."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any

from .config import load_settings, resolve_debug_log_file
from .io_utils import file_lock

_BENIGN_TOKEN_KEYS = {
    "total_tokens",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "effective_tokens",
    "daily_token_limit",
    "estimated_saved_main_output_tokens",
}
_SECRET_WORDS = ("key", "secret", "password", "authorization", "token")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE)
_INLINE_KEY_RE = re.compile(r"\b(?:sk-ant|sk|pk|ghp|gho|gsk|xai|AIza)[A-Za-z0-9_\-]{12,}")
_MAX_DEBUG_LOG_BYTES = 2 * 1024 * 1024


def _scrub_string(value: str) -> str:
    """Mask inline Bearer tokens and common API key prefixes embedded in free text."""
    scrubbed = _BEARER_RE.sub(r"\1***REDACTED***", value)
    return _INLINE_KEY_RE.sub("***REDACTED***", scrubbed)


def sanitize_debug_data(obj: Any) -> Any:
    """Recursively mask sensitive credentials while keeping non-secret token counters intact."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for raw_k, val in obj.items():
            key_str = str(raw_k)
            lower_k = key_str.lower()
            if (
                lower_k not in _BENIGN_TOKEN_KEYS
                and lower_k != "api_key_env"
                and any(word in lower_k for word in _SECRET_WORDS)
            ):
                cleaned[key_str] = "***REDACTED***" if val else ""
            else:
                cleaned[key_str] = sanitize_debug_data(val)
        return cleaned
    if isinstance(obj, list):
        return [sanitize_debug_data(item) for item in obj]
    if isinstance(obj, tuple):
        return [sanitize_debug_data(item) for item in obj]
    if isinstance(obj, str):
        return _scrub_string(obj)
    return obj


def is_debug_mode_enabled(
    config_dir: Path | None = None,
    settings_file: Path | str | None = None,
) -> bool:
    """Return whether real DEBUG logging is enabled in settings.jsonc."""
    try:
        settings = load_settings(config_dir=config_dir, settings_file=settings_file)
        return bool(settings.get("ui", {}).get("debug_mode", False))
    except Exception:  # noqa: BLE001
        return False


def debug_log(
    component: str,
    event: str,
    data: dict[str, Any] | None = None,
    *,
    force: bool = False,
    log_file: Path | str | None = None,
) -> bool:
    """Append a single-line diagnostic record to debug.log when DEBUG mode is enabled."""
    if not force and not is_debug_mode_enabled():
        return False
    try:
        target = resolve_debug_log_file(log_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        ts = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        payload_str = (
            " " + json.dumps(sanitize_debug_data(data), ensure_ascii=False, separators=(",", ":"))
            if data is not None
            else ""
        )
        line = f"{ts} [{component}] {event}{payload_str}\n"
        with file_lock(target):
            if target.is_file() and target.stat().st_size > _MAX_DEBUG_LOG_BYTES:
                rotated = target.with_name(f"{target.name}.1")
                os.replace(target, rotated)
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line)
        return True
    except Exception:  # noqa: BLE001
        return False
