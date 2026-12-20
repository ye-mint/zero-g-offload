"""Token pricing configuration, online FX rate & catalog sync, and dual-currency cost calculator."""

from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import __version__
from .config import (
    DEFAULT_CONFIG_DIR,
    load_settings,
    resolve_settings_file,
    save_settings,
)
from .io_utils import atomic_write_text

DEFAULT_USD_TO_CNY = 6.7

FX_API_URLS = (
    "https://open.er-api.com/v6/latest/USD",
    "https://api.frankfurter.app/latest?from=USD&to=CNY",
)

LITELLM_PRICING_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)

# Mapping from canonical model key in pricing.json to candidate keys in LiteLLM pricing catalog.
ONLINE_MODEL_KEY_MAP: dict[str, tuple[str, ...]] = {
    "deepseek-chat": ("deepseek/deepseek-chat", "deepseek-chat"),
    "deepseek-reasoner": ("deepseek/deepseek-reasoner", "deepseek-reasoner"),
    "deepseek-v3": ("deepseek/deepseek-chat", "openrouter/deepseek/deepseek-chat"),
    "gpt-4o-mini": ("gpt-4o-mini", "openai/gpt-4o-mini"),
    "gpt-4o": ("gpt-4o", "openai/gpt-4o"),
    "o4-mini": ("o4-mini", "openai/o4-mini"),
    "claude-sonnet-4": ("claude-sonnet-4-20250514", "anthropic/claude-sonnet-4-20250514", "claude-3-5-sonnet-20241022"),
    "gemini-2.5-flash": ("gemini/gemini-2.5-flash", "gemini-2.5-flash"),
    "gemini-2.5-pro": ("gemini/gemini-2.5-pro", "gemini-2.5-pro"),
    "qwen-plus": ("dashscope/qwen-plus", "qwen-plus"),
    "qwen-max": ("dashscope/qwen-max", "qwen-max"),
    "grok-3-mini": ("xai/grok-3-mini", "grok-3-mini"),
    "llama-3.3-70b-versatile": ("groq/llama-3.3-70b-versatile", "llama-3.3-70b-versatile"),
    "kimi-k2": ("moonshot/kimi-k2-0711-preview", "kimi-k2-0711-preview"),
    "glm-4-plus": ("zhipuai/glm-4-plus", "glm-4-plus"),
    "doubao-1-5-pro": ("volcengine/doubao-1-5-pro-32k", "doubao-1-5-pro-32k"),
}

DEFAULT_MODELS: dict[str, dict[str, Any]] = {
    "deepseek-flash": {
        "currency": "USD",
        "input_per_1m": 0.30,
        "cache_read_per_1m": 0.006,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 1.20,
    },
    "deepseek-chat": {
        "currency": "USD",
        "input_per_1m": 0.28,
        "cache_read_per_1m": 0.028,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 0.42,
    },
    "deepseek-reasoner": {
        "currency": "USD",
        "input_per_1m": 0.28,
        "cache_read_per_1m": 0.028,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 0.42,
    },
    "deepseek-v3": {
        "currency": "USD",
        "input_per_1m": 0.28,
        "cache_read_per_1m": 0.028,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 0.42,
    },
    "gpt-4o-mini": {
        "currency": "USD",
        "input_per_1m": 0.15,
        "cache_read_per_1m": 0.075,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 0.60,
    },
    "gpt-4o": {
        "currency": "USD",
        "input_per_1m": 2.50,
        "cache_read_per_1m": 1.25,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 10.00,
    },
    "o4-mini": {
        "currency": "USD",
        "input_per_1m": 1.10,
        "cache_read_per_1m": 0.275,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 4.40,
    },
    "claude-sonnet-4": {
        "currency": "USD",
        "input_per_1m": 3.00,
        "cache_read_per_1m": 0.30,
        "cache_write_per_1m": 3.75,
        "output_per_1m": 15.00,
    },
    "gemini-2.5-flash": {
        "currency": "USD",
        "input_per_1m": 0.30,
        "cache_read_per_1m": 0.03,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 2.50,
    },
    "gemini-2.5-pro": {
        "currency": "USD",
        "input_per_1m": 1.25,
        "cache_read_per_1m": 0.125,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 10.00,
    },
    "qwen-plus": {
        "currency": "USD",
        "input_per_1m": 0.40,
        "cache_read_per_1m": 0.0,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 1.20,
    },
    "qwen-max": {
        "currency": "USD",
        "input_per_1m": 1.60,
        "cache_read_per_1m": 0.0,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 6.40,
    },
    "grok-3-mini": {
        "currency": "USD",
        "input_per_1m": 0.30,
        "cache_read_per_1m": 0.075,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 0.50,
    },
    "llama-3.3-70b-versatile": {
        "currency": "USD",
        "input_per_1m": 0.59,
        "cache_read_per_1m": 0.0,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 0.79,
    },
    "kimi-k2": {
        "currency": "USD",
        "input_per_1m": 0.60,
        "cache_read_per_1m": 0.15,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 2.50,
    },
    "glm-4-plus": {
        "currency": "USD",
        "input_per_1m": 0.70,
        "cache_read_per_1m": 0.0,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 0.70,
    },
    "doubao-1-5-pro": {
        "currency": "USD",
        "input_per_1m": 0.11,
        "cache_read_per_1m": 0.0,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 0.28,
    },
    "_default": {
        "currency": "USD",
        "input_per_1m": 0.30,
        "cache_read_per_1m": 0.03,
        "cache_write_per_1m": 0.0,
        "output_per_1m": 1.20,
    },
}

DEFAULT_PRICING: dict[str, Any] = {
    "display_currency": "CNY",
    "usd_to_cny": DEFAULT_USD_TO_CNY,
    "rate_source": "default",
    "rate_updated_at": "",
    "pricing_source": "builtin",
    "pricing_updated_at": "",
    "models": DEFAULT_MODELS,
}


def resolve_pricing_file(
    config_dir: Path | None = None,
    pricing_file: Path | str | None = None,
) -> Path:
    """Resolve pricing.json path from explicit arg, DSH_PRICING_FILE, or config dir."""
    if pricing_file is not None:
        return Path(pricing_file).expanduser().resolve()
    override = os.environ.get("DSH_PRICING_FILE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (config_dir or DEFAULT_CONFIG_DIR) / "pricing.json"


def _validate_price_entry(raw: Any, model_name: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"模型 '{model_name}' 的价格配置必须是对象")
    currency = str(raw.get("currency") or "USD").upper()
    if currency not in ("CNY", "USD"):
        raise ValueError(f"模型 '{model_name}' 的币种仅支持 CNY 或 USD")
    entry: dict[str, Any] = {"currency": currency}
    for key in ("input_per_1m", "cache_read_per_1m", "cache_write_per_1m", "output_per_1m"):
        try:
            val = float(raw.get(key, 0.0))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"模型 '{model_name}' 的字段 '{key}' 必须是数字") from exc
        if val < 0:
            raise ValueError(f"模型 '{model_name}' 的字段 '{key}' 不能为负数")
        entry[key] = round(val, 6)
    return entry


def validate_pricing_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize pricing.json structure."""
    currency = str(raw.get("display_currency") or "CNY").upper()
    if currency not in ("CNY", "USD"):
        raise ValueError("display_currency 仅支持 CNY 或 USD")
    try:
        usd_to_cny = float(raw.get("usd_to_cny", DEFAULT_USD_TO_CNY))
    except (TypeError, ValueError) as exc:
        raise ValueError("usd_to_cny 必须是正数") from exc
    if usd_to_cny <= 0:
        raise ValueError("usd_to_cny 必须大于 0")

    raw_models = raw.get("models")
    if not isinstance(raw_models, dict) or not raw_models:
        raw_models = DEFAULT_MODELS

    models: dict[str, dict[str, Any]] = json.loads(json.dumps(DEFAULT_MODELS))
    for model_name, price_raw in raw_models.items():
        clean_name = str(model_name).strip()
        if not clean_name:
            continue
        models[clean_name] = _validate_price_entry(price_raw, clean_name)

    if "_default" not in models:
        models["_default"] = dict(DEFAULT_MODELS["_default"])

    return {
        "display_currency": currency,
        "usd_to_cny": round(usd_to_cny, 4),
        "rate_source": str(raw.get("rate_source") or "default"),
        "rate_updated_at": str(raw.get("rate_updated_at") or ""),
        "pricing_source": str(raw.get("pricing_source") or "builtin"),
        "pricing_updated_at": str(raw.get("pricing_updated_at") or ""),
        "models": models,
    }


def load_pricing(
    config_dir: Path | None = None,
    pricing_file: Path | str | None = None,
) -> dict[str, Any]:
    """Load and validate pricing configuration (syncing currency preference from settings.jsonc)."""
    target = resolve_pricing_file(config_dir=config_dir, pricing_file=pricing_file)
    if not target.is_file():
        cfg = json.loads(json.dumps(DEFAULT_PRICING))
    else:
        loaded = json.loads(target.read_text(encoding="utf-8"))
        cfg = validate_pricing_config(loaded)

    if pricing_file is None and not os.environ.get("DSH_PRICING_FILE", "").strip():
        s_path = resolve_settings_file(config_dir=config_dir)
        if s_path.is_file():
            settings = load_settings(config_dir=config_dir)
            cfg["display_currency"] = settings["ui"]["display_currency"]
    return cfg


def save_pricing(
    raw_pricing: dict[str, Any],
    config_dir: Path | None = None,
    pricing_file: Path | str | None = None,
) -> dict[str, Any]:
    """Validate and persist pricing configuration."""
    normalized = validate_pricing_config(raw_pricing)
    target = resolve_pricing_file(config_dir=config_dir, pricing_file=pricing_file)
    atomic_write_text(
        target,
        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
    )
    return normalized


def set_display_currency(
    currency: str,
    *,
    config_dir: Path | None = None,
    pricing_file: Path | str | None = None,
) -> dict[str, Any]:
    """Switch display_currency in both pricing.json and settings.jsonc."""
    cfg = load_pricing(config_dir=config_dir, pricing_file=pricing_file)
    cfg["display_currency"] = currency.upper()
    saved = save_pricing(cfg, config_dir=config_dir, pricing_file=pricing_file)
    if pricing_file is None and not os.environ.get("DSH_PRICING_FILE", "").strip():
        s_path = resolve_settings_file(config_dir=config_dir)
        if s_path.is_file():
            settings = load_settings(config_dir=config_dir)
            settings["ui"]["display_currency"] = saved["display_currency"]
            save_settings(settings, config_dir=config_dir, sync_legacy_policy=False)
    return saved


def fetch_usd_to_cny_rate(timeout: float = 5.0) -> tuple[float | None, str]:
    """Fetch live USD->CNY exchange rate from public APIs; return (None, 'default') on failure."""
    for url in FX_API_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"zero-g-offload/{__version__}"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            rates = data.get("rates") if isinstance(data, dict) else None
            if isinstance(rates, dict) and rates.get("CNY"):
                rate = float(rates["CNY"])
                if rate > 0:
                    return round(rate, 4), url
        except Exception:  # noqa: BLE001
            continue
    return None, "default"


def fetch_online_model_prices(timeout: float = 8.0) -> dict[str, dict[str, Any]]:
    """Fetch online USD/1M token pricing catalog and map key models."""
    req = urllib.request.Request(
        LITELLM_PRICING_URL,
        headers={"User-Agent": f"zero-g-offload/{__version__}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        catalog = json.loads(resp.read().decode("utf-8", errors="replace"))

    if not isinstance(catalog, dict):
        raise ValueError("在线定价返回格式无效")

    models: dict[str, dict[str, Any]] = json.loads(json.dumps(DEFAULT_MODELS))
    for canonical, candidates in ONLINE_MODEL_KEY_MAP.items():
        for cand in candidates:
            entry = catalog.get(cand)
            if not isinstance(entry, dict):
                continue
            in_tok = float(entry.get("input_cost_per_token") or 0.0)
            out_tok = float(entry.get("output_cost_per_token") or 0.0)
            if in_tok <= 0 and out_tok <= 0:
                continue
            cr_tok = float(entry.get("cache_read_input_token_cost") or 0.0)
            cw_tok = float(entry.get("cache_creation_input_token_cost") or 0.0)
            models[canonical] = {
                "currency": "USD",
                "input_per_1m": round(in_tok * 1_000_000.0, 6),
                "cache_read_per_1m": round(cr_tok * 1_000_000.0, 6),
                "cache_write_per_1m": round(cw_tok * 1_000_000.0, 6),
                "output_per_1m": round(out_tok * 1_000_000.0, 6),
            }
            break
    return models


def sync_online_pricing(
    *,
    config_dir: Path | None = None,
    pricing_file: Path | str | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Fetch online exchange rate (fallback 6.7) and online model pricing, then save pricing.json."""
    current = load_pricing(config_dir=config_dir, pricing_file=pricing_file)
    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")

    rate, rate_source = fetch_usd_to_cny_rate(timeout=min(timeout, 5.0))
    if rate is not None:
        current["usd_to_cny"] = rate
        current["rate_source"] = rate_source
        current["rate_updated_at"] = now_iso
    elif not current.get("usd_to_cny") or current.get("rate_source") == "default":
        current["usd_to_cny"] = DEFAULT_USD_TO_CNY
        current["rate_source"] = "default"

    try:
        online_models = fetch_online_model_prices(timeout=timeout)
        current["models"] = online_models
        current["pricing_source"] = LITELLM_PRICING_URL
        current["pricing_updated_at"] = now_iso
    except Exception:  # noqa: BLE001
        pass

    return save_pricing(current, config_dir=config_dir, pricing_file=pricing_file)


def ensure_fresh_exchange_rate(
    pricing_cfg: dict[str, Any] | None = None,
    *,
    config_dir: Path | None = None,
    pricing_file: Path | str | None = None,
    max_age_hours: int | None = None,
) -> dict[str, Any]:
    """Refresh FX rate on demand if stale; fallback safely to settings fallback (default 6.7)."""
    cfg = dict(pricing_cfg) if pricing_cfg else load_pricing(config_dir=config_dir, pricing_file=pricing_file)
    if os.environ.get("DSH_OFFLINE_PRICING", "").strip() == "1":
        return cfg

    fallback_rate = DEFAULT_USD_TO_CNY
    refresh_hours = max_age_hours if max_age_hours is not None else 24
    if pricing_file is None and not os.environ.get("DSH_PRICING_FILE", "").strip():
        s_path = resolve_settings_file(config_dir=config_dir)
        if s_path.is_file():
            settings = load_settings(config_dir=config_dir)
            fallback_rate = float(settings["pricing"].get("usd_to_cny_fallback", DEFAULT_USD_TO_CNY))
            if max_age_hours is None:
                refresh_hours = int(settings["pricing"].get("rate_refresh_hours", 24))

    updated_at = str(cfg.get("rate_updated_at") or "").strip()
    is_fresh = False
    if updated_at:
        try:
            dt = datetime.fromisoformat(updated_at)
            if dt.tzinfo is None:
                dt = dt.astimezone()
            is_fresh = (datetime.now().astimezone() - dt) < timedelta(hours=refresh_hours)
        except ValueError:
            is_fresh = False

    if is_fresh:
        return cfg

    rate, rate_source = fetch_usd_to_cny_rate(timeout=3.0)
    if rate is not None:
        cfg["usd_to_cny"] = rate
        cfg["rate_source"] = rate_source
        cfg["rate_updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        return save_pricing(cfg, config_dir=config_dir, pricing_file=pricing_file)

    if not cfg.get("rate_updated_at"):
        cfg["usd_to_cny"] = fallback_rate
        cfg["rate_source"] = "default"
    return cfg


_BOUNDARY_CHARS = ("-", ":", "/", ".", "_", "@")


def match_model_price(model: str, models: dict[str, dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Match model pricing by exact key, trailing namespace segment, boundary prefix, or _default."""
    clean = (model or "").strip()
    if clean in models:
        return clean, models[clean]

    lower = clean.lower()
    lower_map = {k.lower(): (k, v) for k, v in models.items() if k != "_default"}
    if lower in lower_map:
        return lower_map[lower]

    candidates = [lower]
    if "/" in clean:
        tail = clean.rsplit("/", 1)[-1].strip().lower()
        if tail:
            if tail in lower_map:
                return lower_map[tail]
            candidates.append(tail)

    prefix_matches: list[tuple[str, dict[str, Any]]] = []
    for k, v in models.items():
        if k == "_default":
            continue
        k_lower = k.lower()
        for cand in candidates:
            if cand.startswith(k_lower) and (
                len(cand) == len(k_lower) or cand[len(k_lower)] in _BOUNDARY_CHARS
            ):
                prefix_matches.append((k, v))
                break

    if prefix_matches:
        prefix_matches.sort(key=lambda item: len(item[0]), reverse=True)
        return prefix_matches[0]
    return "_default", models.get("_default", DEFAULT_MODELS["_default"])


def calculate_cost(
    usage: dict[str, Any],
    model: str = "deepseek-flash",
    pricing_cfg: dict[str, Any] | None = None,
    *,
    is_local_free: bool = False,
) -> dict[str, Any]:
    """Compute per-call token cost breakdown in original currency, CNY, and USD."""
    if is_local_free:
        return {
            "pricing_model": "local_free",
            "currency": "USD",
            "input_cost": 0.0,
            "cache_read_cost": 0.0,
            "cache_write_cost": 0.0,
            "output_cost": 0.0,
            "total_cost": 0.0,
            "total_cost_cny": 0.0,
            "total_cost_usd": 0.0,
        }

    cfg = pricing_cfg or load_pricing()
    models = cfg.get("models", DEFAULT_MODELS)
    matched_key, price = match_model_price(model, models)
    rate = float(cfg.get("usd_to_cny") or DEFAULT_USD_TO_CNY)

    in_tok = max(0, int(usage.get("input_tokens") or usage.get("inputTokens") or 0))
    cr_tok = max(0, int(usage.get("cache_read_tokens") or usage.get("cacheReadTokens") or 0))
    cw_tok = max(0, int(usage.get("cache_write_tokens") or usage.get("cacheWriteTokens") or 0))
    out_tok = max(0, int(usage.get("output_tokens") or usage.get("outputTokens") or 0))

    input_cost = round((in_tok * float(price.get("input_per_1m", 0.0))) / 1_000_000.0, 6)
    cache_read_cost = round((cr_tok * float(price.get("cache_read_per_1m", 0.0))) / 1_000_000.0, 6)
    cache_write_cost = round((cw_tok * float(price.get("cache_write_per_1m", 0.0))) / 1_000_000.0, 6)
    output_cost = round((out_tok * float(price.get("output_per_1m", 0.0))) / 1_000_000.0, 6)
    total_cost = round(input_cost + cache_read_cost + cache_write_cost + output_cost, 6)

    currency = str(price.get("currency") or "USD").upper()
    if currency == "USD":
        total_cost_usd = total_cost
        total_cost_cny = round(total_cost * rate, 6)
    else:
        total_cost_cny = total_cost
        total_cost_usd = round(total_cost / rate, 6)

    return {
        "pricing_model": matched_key,
        "currency": currency,
        "input_cost": input_cost,
        "cache_read_cost": cache_read_cost,
        "cache_write_cost": cache_write_cost,
        "output_cost": output_cost,
        "total_cost": total_cost,
        "total_cost_cny": total_cost_cny,
        "total_cost_usd": total_cost_usd,
    }
