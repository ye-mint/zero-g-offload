"""Configuration, .env loading, policy presets/persistence, and dsh discovery."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

FRAMEWORK_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_DIR = FRAMEWORK_ROOT / "config"
VALID_MODES = ("read-only", "workspace-write", "danger-full-access")
VALID_LIMIT_MODES = ("tokens", "cost")

POLICY_PRESETS: dict[str, dict[str, Any]] = {
    "conservative": {
        "label": "保守",
        "description": "仅在大型改动或多轮复杂排错时委派，每日限额更严格",
        "allow_auto_delegate": True,
        "context_load_threshold_pct": 75,
        "min_lines_threshold": 150,
        "min_files_threshold": 3,
        "min_steps_threshold": 6,
        "max_turns_per_task": 5,
        "daily_token_limit": 1000000,
        "daily_call_limit": 15,
        "daily_cost_limit_cny": 5.0,
    },
    "balanced": {
        "label": "均衡",
        "description": "推荐默认值：中等以上任务自主委派，兼顾省 Token 与稳健验收",
        "allow_auto_delegate": True,
        "context_load_threshold_pct": 60,
        "min_lines_threshold": 80,
        "min_files_threshold": 2,
        "min_steps_threshold": 4,
        "max_turns_per_task": 8,
        "daily_token_limit": 2000000,
        "daily_call_limit": 30,
        "daily_cost_limit_cny": 20.0,
    },
    "aggressive": {
        "label": "激进",
        "description": "尽可能把细化编写、调研与测试工作下沉给子代理，最大化节省主代理额度",
        "allow_auto_delegate": True,
        "context_load_threshold_pct": 40,
        "min_lines_threshold": 30,
        "min_files_threshold": 1,
        "min_steps_threshold": 2,
        "max_turns_per_task": 12,
        "daily_token_limit": 5000000,
        "daily_call_limit": 80,
        "daily_cost_limit_cny": 50.0,
    },
}

DEFAULT_POLICY: dict[str, Any] = {
    "enabled": True,
    "allow_auto_delegate": True,
    "intensity": "balanced",
    "daily_limit_mode": "cost",
    "context_load_threshold_pct": 60,
    "min_lines_threshold": 80,
    "min_files_threshold": 2,
    "min_steps_threshold": 4,
    "max_turns_per_task": 8,
    "daily_token_limit": 2000000,
    "daily_call_limit": 30,
    "daily_cost_limit_cny": 20.0,
    "allowed_modes": list(VALID_MODES),
}

VALID_LANGUAGES = ("zh-CN", "zh-TW", "en-US")
VALID_CURRENCIES = ("CNY", "USD")

DEFAULT_SETTINGS: dict[str, Any] = {
    "ui": {
        "language": "zh-CN",
        "display_currency": "CNY",
        "auto_refresh_enabled": True,
        "refresh_interval_sec": 15,
        "show_call_details": False,
        "debug_mode": False,
    },
    "policy": dict(DEFAULT_POLICY),
    "pricing": {
        "usd_to_cny_fallback": 6.7,
        "rate_refresh_hours": 24,
    },
}


def strip_jsonc_comments(text: str) -> str:
    """Strip // and /* */ comments from JSONC without disturbing string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escape = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\r", "\n"):
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_dotenv(path: Path) -> dict[str, str]:
    """Parse a .env file into a dict, ignoring comments, blank lines, and empty values."""
    if not path.is_file():
        return {}

    parsed: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue

        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]

        if value:
            parsed[key] = value
    return parsed


def resolve_env_file(env_file: Path | str | None = None) -> Path:
    """Resolve the .env path from explicit argument, DSH_FRAMEWORK_ENV, or framework root."""
    if env_file is not None:
        return Path(env_file).expanduser().resolve()
    override = os.environ.get("DSH_FRAMEWORK_ENV", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return FRAMEWORK_ROOT / ".env"


def resolve_telemetry_file(telemetry_file: Path | str | None = None) -> Path:
    """Resolve the global JSONL usage ledger path."""
    if telemetry_file is not None:
        return Path(telemetry_file).expanduser().resolve()
    override = os.environ.get("DSH_TELEMETRY_FILE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return FRAMEWORK_ROOT / "data" / "usage_history.jsonl"


def resolve_debug_log_file(log_file: Path | str | None = None) -> Path:
    """Resolve the diagnostic DEBUG log file path."""
    if log_file is not None:
        return Path(log_file).expanduser().resolve()
    override = os.environ.get("DSH_DEBUG_LOG_FILE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return FRAMEWORK_ROOT / "data" / "debug.log"


def load_env_vars(
    env_file: Path | str | None = None,
) -> tuple[dict[str, str], str, Path]:
    """Merge .env with process environment (process env wins over non-empty .env values)."""
    resolved_env_path = resolve_env_file(env_file)
    dotenv_vars = parse_dotenv(resolved_env_path)
    merged = os.environ.copy()

    for key, value in dotenv_vars.items():
        if not merged.get(key, "").strip():
            merged[key] = value

    merged.setdefault("PYTHONIOENCODING", "utf-8")

    if os.environ.get("DEEPSEEK_API_KEY", "").strip():
        api_key_source = "env"
    elif dotenv_vars.get("DEEPSEEK_API_KEY", "").strip():
        api_key_source = ".env"
    else:
        api_key_source = "missing"

    return merged, api_key_source, resolved_env_path


def load_defaults(config_dir: Path | None = None) -> dict[str, Any]:
    """Load framework defaults from config/defaults.json."""
    cfg_path = (config_dir or DEFAULT_CONFIG_DIR) / "defaults.json"
    return json.loads(cfg_path.read_text(encoding="utf-8"))


def load_roles(config_dir: Path | None = None) -> dict[str, dict[str, str]]:
    """Load extensible subagent role definitions from config/roles.json."""
    roles_path = (config_dir or DEFAULT_CONFIG_DIR) / "roles.json"
    return json.loads(roles_path.read_text(encoding="utf-8"))


def resolve_policy_file(
    config_dir: Path | None = None,
    policy_file: Path | str | None = None,
) -> Path:
    """Resolve policy.json path from explicit arg, DSH_POLICY_FILE, or config dir."""
    if policy_file is not None:
        return Path(policy_file).expanduser().resolve()
    env_policy = os.environ.get("DSH_POLICY_FILE", "").strip()
    if env_policy:
        return Path(env_policy).expanduser().resolve()
    return (config_dir or DEFAULT_CONFIG_DIR) / "policy.json"


def _detect_intensity(policy: dict[str, Any]) -> str:
    keys = (
        "allow_auto_delegate",
        "context_load_threshold_pct",
        "min_lines_threshold",
        "min_files_threshold",
        "min_steps_threshold",
        "max_turns_per_task",
        "daily_token_limit",
        "daily_call_limit",
        "daily_cost_limit_cny",
    )
    for preset_name, preset_vals in POLICY_PRESETS.items():
        if all(policy.get(k) == preset_vals[k] for k in keys):
            return preset_name
    return "custom"


def validate_and_normalize_policy(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize policy fields with safe bounds."""
    normalized = dict(DEFAULT_POLICY)
    normalized["enabled"] = bool(raw.get("enabled", normalized["enabled"]))
    normalized["allow_auto_delegate"] = bool(
        raw.get("allow_auto_delegate", normalized["allow_auto_delegate"])
    )

    int_bounds = {
        "context_load_threshold_pct": (0, 100),
        "min_lines_threshold": (1, 10000),
        "min_files_threshold": (1, 1000),
        "min_steps_threshold": (1, 500),
        "max_turns_per_task": (1, 100),
        "daily_token_limit": (0, 1000000000),
        "daily_call_limit": (0, 100000),
    }
    for field, (low, high) in int_bounds.items():
        val = raw.get(field, normalized[field])
        try:
            num = int(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"策略字段 '{field}' 必须是整数") from exc
        if num < low or num > high:
            raise ValueError(f"策略字段 '{field}' 超出允许范围 [{low}, {high}]")
        normalized[field] = num

    raw_cost_limit = raw.get("daily_cost_limit_cny", normalized["daily_cost_limit_cny"])
    try:
        cost_limit = round(float(raw_cost_limit), 4)
    except (TypeError, ValueError) as exc:
        raise ValueError("策略字段 'daily_cost_limit_cny' 必须是数字") from exc
    if cost_limit < 0 or cost_limit > 1000000:
        raise ValueError("策略字段 'daily_cost_limit_cny' 超出允许范围 [0, 1000000]")
    normalized["daily_cost_limit_cny"] = cost_limit

    raw_limit_mode = str(raw.get("daily_limit_mode", normalized["daily_limit_mode"]) or "cost").strip().lower()
    if raw_limit_mode not in VALID_LIMIT_MODES:
        raise ValueError(f"策略字段 'daily_limit_mode' 无效 '{raw_limit_mode}'，可选: {', '.join(VALID_LIMIT_MODES)}")
    normalized["daily_limit_mode"] = raw_limit_mode

    raw_modes = raw.get("allowed_modes", normalized["allowed_modes"])
    if not isinstance(raw_modes, list):
        raise ValueError("策略字段 'allowed_modes' 必须是数组")
    filtered_modes = [m for m in raw_modes if m in VALID_MODES]
    if not filtered_modes:
        raise ValueError("策略字段 'allowed_modes' 至少需包含一个有效权限模式")
    # Preserve canonical order and deduplicate
    normalized["allowed_modes"] = [m for m in VALID_MODES if m in filtered_modes]
    normalized["intensity"] = _detect_intensity(normalized)
    return normalized


def resolve_settings_file(
    config_dir: Path | None = None,
    settings_file: Path | str | None = None,
) -> Path:
    """Resolve settings.jsonc path from explicit arg, DSH_SETTINGS_FILE, or config dir."""
    if settings_file is not None:
        return Path(settings_file).expanduser().resolve()
    env_settings = os.environ.get("DSH_SETTINGS_FILE", "").strip()
    if env_settings:
        return Path(env_settings).expanduser().resolve()
    return (config_dir or DEFAULT_CONFIG_DIR) / "settings.jsonc"


def validate_and_normalize_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize unified settings structure."""
    raw_ui = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}
    lang = str(raw_ui.get("language") or "zh-CN").strip()
    if lang not in VALID_LANGUAGES:
        raise ValueError(f"语言设置无效 '{lang}'，可选: {', '.join(VALID_LANGUAGES)}")
    cur = str(raw_ui.get("display_currency") or "CNY").strip().upper()
    if cur not in VALID_CURRENCIES:
        raise ValueError(f"币种设置无效 '{cur}'，可选: {', '.join(VALID_CURRENCIES)}")
    try:
        interval = int(raw_ui.get("refresh_interval_sec", 15))
    except (TypeError, ValueError) as exc:
        raise ValueError("refresh_interval_sec 必须是整数") from exc
    if interval < 5 or interval > 300:
        raise ValueError("refresh_interval_sec 必须在 [5, 300] 秒之间")

    ui_norm = {
        "language": lang,
        "display_currency": cur,
        "auto_refresh_enabled": bool(raw_ui.get("auto_refresh_enabled", True)),
        "refresh_interval_sec": interval,
        "show_call_details": bool(raw_ui.get("show_call_details", False)),
        "debug_mode": bool(raw_ui.get("debug_mode", False)),
    }

    raw_policy = raw.get("policy") if isinstance(raw.get("policy"), dict) else {}
    policy_norm = validate_and_normalize_policy(raw_policy)

    raw_pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}
    try:
        fallback_rate = round(float(raw_pricing.get("usd_to_cny_fallback", 6.7)), 4)
    except (TypeError, ValueError) as exc:
        raise ValueError("usd_to_cny_fallback 必须是数字") from exc
    if fallback_rate <= 0:
        raise ValueError("usd_to_cny_fallback 必须大于 0")
    try:
        refresh_hours = int(raw_pricing.get("rate_refresh_hours", 24))
    except (TypeError, ValueError) as exc:
        raise ValueError("rate_refresh_hours 必须是整数") from exc
    if refresh_hours < 1 or refresh_hours > 168:
        raise ValueError("rate_refresh_hours 必须在 [1, 168] 小时之间")

    return {
        "ui": ui_norm,
        "policy": policy_norm,
        "pricing": {
            "usd_to_cny_fallback": fallback_rate,
            "rate_refresh_hours": refresh_hours,
        },
    }


def render_settings_jsonc(settings: dict[str, Any]) -> str:
    """Serialize unified settings with readable English comments for offline editing."""
    ui = settings["ui"]
    pol = settings["policy"]
    pri = settings["pricing"]
    modes_json = json.dumps(pol["allowed_modes"], ensure_ascii=False)
    return (
        "// Subagent Offloader Unified Configuration File (JSONC)\n"
        "// Safe to edit offline while the plugin is not running.\n"
        "// All fields are validated automatically on next load.\n"
        "{\n"
        "  // UI & Display Preferences\n"
        '  "ui": {\n'
        '    // Dashboard UI language: "zh-CN" (Simplified Chinese), "zh-TW" (Traditional Chinese), or "en-US" (English)\n'
        f'    "language": {json.dumps(ui["language"])},\n\n'
        '    // Primary display currency for costs: "CNY" or "USD"\n'
        f'    "display_currency": {json.dumps(ui["display_currency"])},\n\n'
        "    // Enable periodic background refresh in the dashboard UI\n"
        f'    "auto_refresh_enabled": {json.dumps(ui["auto_refresh_enabled"])},\n\n'
        "    // Auto-refresh interval in seconds (valid range: 5 - 300)\n"
        f'    "refresh_interval_sec": {ui["refresh_interval_sec"]},\n\n'
        "    // Show per-call detail table at the bottom of Activity Monitor\n"
        "    // Keep false by default to minimize payload size and cache usage\n"
        f'    "show_call_details": {json.dumps(ui["show_call_details"])},\n\n'
        "    // Enable DEBUG mode to write diagnostic logs to data/debug.log (secrets are auto-redacted)\n"
        f'    "debug_mode": {json.dumps(ui["debug_mode"])}\n'
        "  },\n\n"
        "  // Subagent Delegation Policy & Circuit Breakers\n"
        '  "policy": {\n'
        "    // Master kill switch for all subagent executions\n"
        f'    "enabled": {json.dumps(pol["enabled"])},\n\n'
        "    // Allow the primary agent to autonomously delegate tasks based on thresholds below\n"
        f'    "allow_auto_delegate": {json.dumps(pol["allow_auto_delegate"])},\n\n'
        '    // Active intensity preset: "conservative" | "balanced" | "aggressive" | "custom"\n'
        f'    "intensity": {json.dumps(pol["intensity"])},\n\n'
        '    // Active daily quota mode: "cost" (CNY cap) or "tokens" (token cap) — only the active mode is enforced\n'
        f'    "daily_limit_mode": {json.dumps(pol["daily_limit_mode"])},\n\n'
        "    // Primary agent context load % threshold to proactively offload tasks (0 = disabled, 1 - 100)\n"
        f'    "context_load_threshold_pct": {pol["context_load_threshold_pct"]},\n\n'
        "    // Minimum estimated changed/added lines to trigger autonomous delegation\n"
        f'    "min_lines_threshold": {pol["min_lines_threshold"]},\n\n'
        "    // Minimum number of involved files to trigger autonomous delegation\n"
        f'    "min_files_threshold": {pol["min_files_threshold"]},\n\n'
        "    // Minimum expected tool/test steps to trigger autonomous delegation\n"
        f'    "min_steps_threshold": {pol["min_steps_threshold"]},\n\n'
        "    // Maximum resume turns allowed per logical task name\n"
        f'    "max_turns_per_task": {pol["max_turns_per_task"]},\n\n'
        "    // Daily hard cap on total subagent tokens (0 = unlimited)\n"
        f'    "daily_token_limit": {pol["daily_token_limit"]},\n\n'
        "    // Daily hard cap on total subagent calls (0 = unlimited)\n"
        f'    "daily_call_limit": {pol["daily_call_limit"]},\n\n'
        "    // Daily hard cap on total subagent cost in CNY (0 = unlimited)\n"
        f'    "daily_cost_limit_cny": {pol["daily_cost_limit_cny"]},\n\n'
        '    // Allowed sandbox permission modes: "read-only", "workspace-write", "danger-full-access"\n'
        f'    "allowed_modes": {modes_json}\n'
        "  },\n\n"
        "  // Exchange Rate & Online Pricing Sync Behavior\n"
        '  "pricing": {\n'
        "    // Fallback USD -> CNY exchange rate used when online rate fetching fails\n"
        f'    "usd_to_cny_fallback": {pri["usd_to_cny_fallback"]},\n\n'
        "    // Minimum hours between automatic online exchange rate refreshes (1 - 168)\n"
        f'    "rate_refresh_hours": {pri["rate_refresh_hours"]}\n'
        "  }\n"
        "}\n"
    )


def load_settings(
    config_dir: Path | None = None,
    settings_file: Path | str | None = None,
) -> dict[str, Any]:
    """Load and normalize unified settings from settings.jsonc."""
    target = resolve_settings_file(config_dir=config_dir, settings_file=settings_file)
    if not target.is_file():
        return validate_and_normalize_settings(DEFAULT_SETTINGS)
    stripped = strip_jsonc_comments(target.read_text(encoding="utf-8"))
    loaded = json.loads(stripped)
    if not isinstance(loaded, dict):
        return validate_and_normalize_settings(DEFAULT_SETTINGS)
    return validate_and_normalize_settings(loaded)


def save_settings(
    raw_settings: dict[str, Any],
    config_dir: Path | None = None,
    settings_file: Path | str | None = None,
    *,
    sync_legacy_policy: bool = True,
) -> dict[str, Any]:
    """Validate and persist unified settings.jsonc with English comments."""
    normalized = validate_and_normalize_settings(raw_settings)
    target = resolve_settings_file(config_dir=config_dir, settings_file=settings_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_settings_jsonc(normalized), encoding="utf-8")

    if sync_legacy_policy and settings_file is None and (
        not os.environ.get("DSH_SETTINGS_FILE", "").strip()
        or os.environ.get("DSH_POLICY_FILE", "").strip()
    ):
        pol_path = resolve_policy_file(config_dir=config_dir)
        pol_path.parent.mkdir(parents=True, exist_ok=True)
        pol_path.write_text(
            json.dumps(normalized["policy"], ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return normalized


def load_policy(
    config_dir: Path | None = None,
    policy_file: Path | str | None = None,
) -> dict[str, Any]:
    """Load and normalize delegation policy from explicit policy_file or unified settings.jsonc."""
    if policy_file is None and not os.environ.get("DSH_POLICY_FILE", "").strip():
        s_path = resolve_settings_file(config_dir=config_dir)
        if s_path.is_file():
            return load_settings(config_dir=config_dir)["policy"]

    target = resolve_policy_file(config_dir=config_dir, policy_file=policy_file)
    policy = dict(DEFAULT_POLICY)
    if target.is_file():
        loaded = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            policy.update(loaded)
    return validate_and_normalize_policy(policy)


def save_policy(
    raw_policy: dict[str, Any],
    config_dir: Path | None = None,
    policy_file: Path | str | None = None,
) -> dict[str, Any]:
    """Validate and persist delegation policy to policy.json and settings.jsonc."""
    normalized = validate_and_normalize_policy(raw_policy)
    target = resolve_policy_file(config_dir=config_dir, policy_file=policy_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    if policy_file is None and not os.environ.get("DSH_POLICY_FILE", "").strip():
        cur_settings = load_settings(config_dir=config_dir)
        cur_settings["policy"] = normalized
        save_settings(cur_settings, config_dir=config_dir, sync_legacy_policy=False)
    return normalized


def apply_policy_preset(
    intensity: str,
    config_dir: Path | None = None,
    policy_file: Path | str | None = None,
) -> dict[str, Any]:
    """Apply a named intensity preset while preserving enabled, daily_limit_mode, and allowed_modes."""
    if intensity not in POLICY_PRESETS:
        raise ValueError(f"未知策略档位 '{intensity}'，可选: {', '.join(POLICY_PRESETS)}")
    current = load_policy(config_dir=config_dir, policy_file=policy_file)
    preset = POLICY_PRESETS[intensity]
    updated = {
        **current,
        "intensity": intensity,
        "daily_limit_mode": current.get("daily_limit_mode", "cost"),
        "allow_auto_delegate": preset["allow_auto_delegate"],
        "context_load_threshold_pct": preset["context_load_threshold_pct"],
        "min_lines_threshold": preset["min_lines_threshold"],
        "min_files_threshold": preset["min_files_threshold"],
        "min_steps_threshold": preset["min_steps_threshold"],
        "max_turns_per_task": preset["max_turns_per_task"],
        "daily_token_limit": preset["daily_token_limit"],
        "daily_call_limit": preset["daily_call_limit"],
        "daily_cost_limit_cny": preset["daily_cost_limit_cny"],
    }
    return save_policy(updated, config_dir=config_dir, policy_file=policy_file)


def resolve_dsh_binary(env: dict[str, str] | None = None) -> str | None:
    """Locate the dsh executable via DSH_BIN, PATH, or default Windows install location."""
    lookup_env = env if env is not None else os.environ
    env_bin = lookup_env.get("DSH_BIN", "").strip()
    if env_bin:
        return env_bin

    which_bin = shutil.which("dsh", path=lookup_env.get("PATH"))
    if which_bin:
        return which_bin

    local_app_data = lookup_env.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidate = (
            Path(local_app_data)
            / "Programs"
            / "DeepSeek Harness"
            / "resources"
            / "runtime"
            / "cli"
            / "bin"
            / "dsh.cmd"
        )
        if candidate.is_file():
            return str(candidate)

    return None
