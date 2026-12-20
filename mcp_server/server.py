#!/usr/bin/env python3
"""MCP App server exposing universal subagent monitoring, pricing, API, and settings controls."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from zero_g_offload.adapters import get_adapter, list_adapter_types  # noqa: E402
from zero_g_offload.cli import build_doctor_report  # noqa: E402
from zero_g_offload.config import (  # noqa: E402
    POLICY_PRESETS,
    apply_policy_preset,
    load_env_vars,
    load_policy,
    load_roles,
    load_settings,
    resolve_debug_log_file,
    resolve_settings_file,
    save_policy,
    save_settings,
)
from zero_g_offload.debug_log import debug_log  # noqa: E402
from zero_g_offload.policy_guard import compute_remaining_quota, evaluate_policy_guard  # noqa: E402
from zero_g_offload.pricing import (  # noqa: E402
    ensure_fresh_exchange_rate,
    load_pricing,
    save_pricing,
    set_display_currency,
    sync_online_pricing,
)
from zero_g_offload.providers import (  # noqa: E402
    build_mcp_client_configs,
    delete_provider,
    get_provider,
    list_providers_with_status,
    list_vendor_presets,
    load_providers,
    set_active_provider,
    set_env_secret,
    set_fallback_provider,
    set_role_provider,
    upsert_provider,
)
from zero_g_offload.telemetry import load_usage_records, summarize_usage  # noqa: E402

APP_URI = "ui://zero-g-offload/dashboard.html"
DASHBOARD_HTML_PATH = PLUGIN_ROOT / "ui" / "dist" / "dashboard.html"

OPEN_DASHBOARD_META: dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "Zero-G Offload"},
            {"type": "global", "title": "Zero-G Offload"},
        ]
    },
}

APP_ONLY_META: dict[str, Any] = {"ui": {"visibility": ["app"]}}

mcp = FastMCP("zero-g-offload-monitor")


def assemble_dashboard_state(
    *,
    live_doctor: bool = False,
    include_debug: bool | None = None,
) -> dict[str, Any]:
    """Build the complete structured payload consumed by the MCP App dashboard."""
    env, _source, _env_path = load_env_vars()
    settings = load_settings()
    settings_path = resolve_settings_file()
    debug_log_path = resolve_debug_log_file()
    policy = load_policy()
    pricing = ensure_fresh_exchange_rate(load_pricing())
    show_details = bool(settings["ui"]["show_call_details"]) if include_debug is None else bool(include_debug)
    records = load_usage_records()
    usage = summarize_usage(
        records,
        pricing_cfg=pricing,
        recent_limit=25 if show_details else 0,
    )
    doctor_report, _code = build_doctor_report(live=live_doctor)
    active_provider, providers = list_providers_with_status(env)
    providers_raw = load_providers()
    fallback_provider = str(providers_raw.get("fallback_provider") or "")
    role_providers = dict(providers_raw.get("role_providers") or {})
    return {
        "debug_enabled": show_details,
        "settings": settings,
        "settings_file": str(settings_path),
        "settings_uri": settings_path.as_uri(),
        "debug_log_file": str(debug_log_path),
        "debug_log_uri": debug_log_path.as_uri(),
        "policy": policy,
        "presets": POLICY_PRESETS,
        "roles": load_roles(),
        "usage": usage,
        "pricing": pricing,
        "active_provider": active_provider,
        "fallback_provider": fallback_provider,
        "role_providers": role_providers,
        "providers": providers,
        "vendor_presets": list_vendor_presets(),
        "adapters": list_adapter_types(),
        "mcp_exports": build_mcp_client_configs(),
        "doctor": {
            "ready": doctor_report["ready"],
            "status": doctor_report["status"],
            "dsh_bin": doctor_report["dsh_bin"],
            "active_provider": doctor_report["active_provider"],
            "active_model": doctor_report["active_model"],
            "api_key": doctor_report["api_key"],
            "next_step": doctor_report.get("next_step"),
            "live_check": doctor_report.get("live_check"),
        },
    }


_INTENSITY_LABELS: dict[str, dict[str, str]] = {
    "zh-CN": {"conservative": "保守", "balanced": "均衡", "aggressive": "激进", "custom": "自定义"},
    "zh-TW": {"conservative": "保守", "balanced": "均衡", "aggressive": "激進", "custom": "自訂"},
    "en-US": {"conservative": "Conservative", "balanced": "Balanced", "aggressive": "Aggressive", "custom": "Custom"},
}

_SUMMARY_PREFIXES: dict[str, dict[str, str]] = {
    "zh-CN": {
        "dashboard": "Zero-G Offload",
        "Settings saved": "设置已保存",
        "Preset applied": "已切换为「{preset}」策略",
        "Policy updated": "策略已保存并生效",
        "Provider switched": "已切换激活模型",
        "Fallback switched": "已更新备选故障转移模型",
        "Role routing updated": "已更新角色模型路由",
        "Provider saved": "已保存模型 {provider_id}",
        "Provider deleted": "已删除模型 {provider_id}",
        "Pricing updated": "计价配置已更新",
        "Currency switched": "已切换显示币种",
        "Online pricing synced": "已同步实时汇率与模型定价",
        "Environment test finished": "环境自检完成",
    },
    "zh-TW": {
        "dashboard": "Zero-G Offload",
        "Settings saved": "設定已儲存",
        "Preset applied": "已切換為「{preset}」策略",
        "Policy updated": "策略已儲存並生效",
        "Provider switched": "已切換啟用模型",
        "Fallback switched": "已更新備援故障轉移模型",
        "Role routing updated": "已更新角色模型路由",
        "Provider saved": "已儲存模型 {provider_id}",
        "Provider deleted": "已刪除模型 {provider_id}",
        "Pricing updated": "計價設定已更新",
        "Currency switched": "已切換顯示幣別",
        "Online pricing synced": "已同步即時匯率與模型定價",
        "Environment test finished": "環境自檢完成",
    },
    "en-US": {
        "dashboard": "Zero-G Offload",
        "Settings saved": "Settings saved",
        "Preset applied": "Switched to {preset} preset",
        "Policy updated": "Policy updated",
        "Provider switched": "Provider switched",
        "Fallback switched": "Fallback provider updated",
        "Role routing updated": "Role provider routing updated",
        "Provider saved": "Saved provider {provider_id}",
        "Provider deleted": "Deleted provider {provider_id}",
        "Pricing updated": "Pricing updated",
        "Currency switched": "Currency switched",
        "Online pricing synced": "Online pricing synced",
        "Environment test finished": "Environment test finished",
    },
}


def _summary_text(state: dict[str, Any], prefix: str = "dashboard", **fmt_vars: Any) -> str:
    policy = state["policy"]
    today = state["usage"]["today"]
    cur = state["pricing"].get("display_currency", "CNY")
    cost = today["cost_usd"] if cur == "USD" else today["cost_cny"]
    sym = "$" if cur == "USD" else "¥"
    lang = str(state.get("settings", {}).get("ui", {}).get("language") or "zh-CN")
    if lang not in _INTENSITY_LABELS:
        lang = "zh-CN"

    intensity_key = str(policy.get("intensity") or "balanced")
    preset_label = _INTENSITY_LABELS[lang].get(intensity_key, intensity_key)
    tmpl = _SUMMARY_PREFIXES[lang].get(prefix, prefix)
    head = tmpl.format(preset=preset_label, **fmt_vars)

    if lang == "zh-CN":
        return (
            f"{head}：服务商={state['active_provider']}，启用={policy['enabled']}，"
            f"策略={preset_label}，今日={today['calls']} 次 / {today['total_tokens']} tokens / {sym}{cost:.2f}。"
        )
    if lang == "zh-TW":
        return (
            f"{head}：服務商={state['active_provider']}，啟用={policy['enabled']}，"
            f"策略={preset_label}，今日={today['calls']} 次 / {today['total_tokens']} tokens / {sym}{cost:.2f}。"
        )
    return (
        f"{head}: provider={state['active_provider']}, enabled={policy['enabled']}, "
        f"intensity={preset_label}, today={today['calls']} calls / "
        f"{today['total_tokens']} tokens / {sym}{cost:.2f}."
    )


@mcp.resource(
    APP_URI,
    name="Zero-G Offload Dashboard",
    mime_type="text/html;profile=mcp-app",
    meta={"ui": {"prefersBorder": False}},
)
def dashboard_html() -> str:
    """Serve the self-contained single-file MCP App HTML."""
    if not DASHBOARD_HTML_PATH.is_file():
        return (
            "<!DOCTYPE html><html><body><p>Dashboard UI not built yet: "
            f"{DASHBOARD_HTML_PATH}</p></body></html>"
        )
    return DASHBOARD_HTML_PATH.read_text(encoding="utf-8")


@mcp.tool(
    name="open_dashboard",
    title="Open Zero-G Offload",
    description="Open the Zero-G Offload activity monitor, API manager, policy controller, and settings panel.",
    meta=OPEN_DASHBOARD_META,
)
def open_dashboard() -> CallToolResult:
    """Open the Zero-G Offload dashboard."""
    state = assemble_dashboard_state()
    debug_log("mcp", "open_dashboard", {"provider": state["active_provider"], "ready": state["doctor"]["ready"]})
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state))],
        structuredContent=state,
    )


@mcp.tool(
    name="get_offload_status",
    title="Check Zero-G Offload Status",
    description="Return a compact preflight snapshot of readiness, active provider/model, policy thresholds, today's usage, and remaining quota without launching any subagent.",
)
def get_offload_status(
    mode: str | None = None,
    provider: str | None = None,
    role: str | None = None,
) -> CallToolResult:
    """LLM-visible compact preflight tool for checking offload readiness and quota."""
    report, _code = build_doctor_report(live=False)
    policy = report["policy"]
    today = report["today_usage"]
    remaining_quota = report.get("remaining_quota") or compute_remaining_quota(policy, today)
    policy_block = evaluate_policy_guard(policy, today, mode=mode)

    checked_provider: dict[str, Any] = {
        "id": report["active_provider"],
        "adapter": report["active_adapter"],
        "model": report["active_model"],
        "ready": bool(report["provider_health"].get("ready")),
    }
    if (provider and provider.strip()) or (role and role.strip()):
        try:
            env, _src, _env_path = load_env_vars()
            pid, pcfg = get_provider(
                provider.strip() if (provider and provider.strip()) else None,
                role=role.strip() if (role and role.strip()) else None,
            )
            phealth = get_adapter(str(pcfg.get("adapter") or "dsh")).check_health(pcfg, env)
            checked_provider = {
                "id": pid,
                "adapter": pcfg.get("adapter"),
                "model": pcfg.get("model"),
                "ready": bool(phealth.get("ready")),
            }
        except ValueError as exc:
            return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)

    blocked = policy_block is not None
    overall_ready = bool(checked_provider["ready"] and not blocked)
    payload: dict[str, Any] = {
        "ready": overall_ready,
        "status": "ok" if overall_ready else "warning",
        "active_provider": report["active_provider"],
        "active_model": report["active_model"],
        "checked_provider": checked_provider,
        "policy_enabled": bool(policy.get("enabled", True)),
        "delegation_mode": policy.get("delegation_mode", "auto"),
        "intensity": policy.get("intensity", "balanced"),
        "permission_mode": policy.get("permission_mode", "follow-primary"),
        "allowed_modes": policy.get("allowed_modes", []),
        "daily_limit_mode": policy.get("daily_limit_mode", "cost"),
        "today": {
            "calls": int(today.get("calls") or 0),
            "steps": int(today.get("steps") or 0),
            "effective_tokens": int(today.get("effective_tokens") or 0),
            "total_tokens": int(today.get("total_tokens") or 0),
            "cost_cny": float(today.get("cost_cny") or 0.0),
            "cost_usd": float(today.get("cost_usd") or 0.0),
        },
        "remaining_quota": remaining_quota,
        "blocked": blocked,
        "policy_block": policy_block,
        "next_step": policy_block["error_message"] if policy_block else report.get("next_step"),
    }
    summary_line = (
        f"ready={overall_ready}, provider={checked_provider['id']} ({checked_provider['model']}), "
        f"intensity={payload['intensity']}, today={payload['today']['calls']} calls / "
        f"¥{payload['today']['cost_cny']:.2f}, blocked={blocked}"
    )
    debug_log("mcp", "get_offload_status", {"ready": overall_ready, "provider": checked_provider["id"], "blocked": blocked})
    return CallToolResult(
        content=[TextContent(type="text", text=summary_line)],
        structuredContent=payload,
    )


@mcp.tool(
    name="get_usage_summary",
    title="Get Zero-G Usage Summary",
    description="Return compact token usage and dual-currency cost summary by period ('today', 'this_week', 'this_month', or 'all_time'), broken down by provider and top conversations.",
)
def get_usage_summary(period: str = "today", top_conversations: int = 5) -> CallToolResult:
    """LLM-visible compact usage & cost summary tool without large calendar/preset blobs."""
    valid_periods = ("today", "this_week", "this_month", "all_time")
    clean_period = (period or "today").strip()
    if clean_period not in valid_periods:
        return CallToolResult(
            content=[TextContent(type="text", text=f"Invalid period '{clean_period}'; choose from {', '.join(valid_periods)}.")],
            isError=True,
        )

    top_n = max(0, min(20, int(top_conversations)))
    pricing = ensure_fresh_exchange_rate(load_pricing())
    usage = summarize_usage(load_usage_records(), pricing_cfg=pricing, recent_limit=0)
    bucket = usage[clean_period]
    convs = [
        {
            "conversation_id": c["conversation_id"],
            "conversation_label": c["conversation_label"],
            "calls": c["calls"],
            "effective_tokens": c["effective_tokens"],
            "total_tokens": c["total_tokens"],
            "cost_cny": c["cost_cny"],
            "cost_usd": c["cost_usd"],
        }
        for c in usage["by_conversation"][:top_n]
    ]
    payload = {
        "period": clean_period,
        "display_currency": usage["display_currency"],
        "usd_to_cny": usage["usd_to_cny"],
        "summary": bucket,
        "by_provider": usage["by_provider"],
        "top_conversations": convs,
    }
    cur = payload["display_currency"]
    sym = "$" if cur == "USD" else "¥"
    cost_val = bucket["cost_usd"] if cur == "USD" else bucket["cost_cny"]
    line = (
        f"period={clean_period}: {bucket['calls']} calls, "
        f"{bucket['effective_tokens']} effective tokens ({bucket['total_tokens']} total), "
        f"{sym}{cost_val:.2f}."
    )
    debug_log("mcp", "get_usage_summary", {"period": clean_period, "calls": bucket["calls"]})
    return CallToolResult(
        content=[TextContent(type="text", text=line)],
        structuredContent=payload,
    )


@mcp.tool(
    name="app_get_dashboard_state",
    title="Get Latest Dashboard State",
    meta=APP_ONLY_META,
)
def app_get_dashboard_state(include_debug: bool | None = None) -> CallToolResult:
    """App-only tool for live polling and manual refresh."""
    state = assemble_dashboard_state(include_debug=include_debug)
    return CallToolResult(
        content=[TextContent(type="text", text="ok")],
        structuredContent=state,
    )


@mcp.tool(
    name="app_update_settings",
    title="Save UI & General Settings",
    meta=APP_ONLY_META,
)
def app_update_settings(ui: dict[str, Any], enabled: bool | None = None) -> CallToolResult:
    """App-only tool to persist language, currency, refresh interval, call detail, plugin switch, and debug mode."""
    try:
        current = load_settings()
        merged_ui = {**current["ui"], **(ui or {})}
        merged_policy = (
            {**current["policy"], "enabled": bool(enabled)}
            if enabled is not None
            else dict(current["policy"])
        )
        saved = save_settings({**current, "ui": merged_ui, "policy": merged_policy})
        set_display_currency(saved["ui"]["display_currency"])
        if saved["ui"].get("debug_mode"):
            debug_log("mcp", "app_update_settings", {"ui": saved["ui"], "enabled": saved["policy"]["enabled"]})
    except ValueError as exc:
        debug_log("mcp", "app_update_settings_error", {"error": str(exc)})
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state(include_debug=saved["ui"]["show_call_details"])
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Settings saved"))],
        structuredContent=state,
    )


def _open_path_in_os(target: Path) -> None:
    if hasattr(os, "startfile"):
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


@mcp.tool(
    name="app_open_config_file",
    title="Open Configuration File",
    meta=APP_ONLY_META,
)
def app_open_config_file() -> CallToolResult:
    """App-only tool to open config/settings.jsonc in the OS default editor as fallback."""
    settings_path = resolve_settings_file()
    if not settings_path.is_file():
        save_settings(load_settings())
    try:
        _open_path_in_os(settings_path)
    except OSError as exc:
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    return CallToolResult(
        content=[TextContent(type="text", text=str(settings_path))],
        structuredContent={"settings_file": str(settings_path)},
    )


@mcp.tool(
    name="app_open_run_log",
    title="Open Execution Log File",
    meta=APP_ONLY_META,
)
def app_open_run_log(log_file: str) -> CallToolResult:
    """App-only tool to open a recorded .jsonl execution log after verifying it exists in telemetry."""
    if not log_file or not str(log_file).strip():
        return CallToolResult(content=[TextContent(type="text", text="Missing log_file")], isError=True)
    target = Path(log_file).expanduser().resolve()
    known_logs: set[str] = set()
    for rec in load_usage_records():
        rf = str(rec.get("log_file") or "").strip()
        if rf:
            try:
                known_logs.add(str(Path(rf).expanduser().resolve()))
            except OSError:
                continue
    if str(target) not in known_logs or target.suffix != ".jsonl" or not target.is_file():
        return CallToolResult(
            content=[TextContent(type="text", text="Log file is not registered in usage history or does not exist.")],
            isError=True,
        )
    try:
        _open_path_in_os(target)
    except OSError as exc:
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    return CallToolResult(
        content=[TextContent(type="text", text=str(target))],
        structuredContent={"log_file": str(target)},
    )


@mcp.tool(
    name="app_open_debug_log",
    title="Open DEBUG Log File",
    meta=APP_ONLY_META,
)
def app_open_debug_log() -> CallToolResult:
    """App-only tool to ensure data/debug.log exists and open it in the OS default viewer."""
    log_path = resolve_debug_log_file()
    if not log_path.is_file():
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("# Zero-G Offload DEBUG Log\n", encoding="utf-8")
    try:
        _open_path_in_os(log_path)
    except OSError as exc:
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    return CallToolResult(
        content=[TextContent(type="text", text=str(log_path))],
        structuredContent={"debug_log_file": str(log_path)},
    )


@mcp.tool(
    name="app_apply_preset",
    title="Apply Policy Preset",
    meta=APP_ONLY_META,
)
def app_apply_preset(intensity: str) -> CallToolResult:
    """App-only tool to switch policy intensity preset."""
    try:
        apply_policy_preset(intensity)
        debug_log("mcp", "app_apply_preset", {"intensity": intensity})
    except ValueError as exc:
        debug_log("mcp", "app_apply_preset_error", {"intensity": intensity, "error": str(exc)})
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state()
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Preset applied"))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_update_policy",
    title="Save Custom Policy",
    meta=APP_ONLY_META,
)
def app_update_policy(policy: dict[str, Any]) -> CallToolResult:
    """App-only tool to validate and persist custom policy settings."""
    try:
        saved = save_policy(policy)
        debug_log("mcp", "app_update_policy", {"intensity": saved["intensity"], "enabled": saved["enabled"]})
    except ValueError as exc:
        debug_log("mcp", "app_update_policy_error", {"error": str(exc)})
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state()
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Policy updated"))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_set_active_provider",
    title="Set Active Provider",
    meta=APP_ONLY_META,
)
def app_set_active_provider(provider_id: str) -> CallToolResult:
    """App-only tool to switch active_provider."""
    try:
        set_active_provider(provider_id)
        debug_log("mcp", "app_set_active_provider", {"provider_id": provider_id})
    except ValueError as exc:
        debug_log("mcp", "app_set_active_provider_error", {"provider_id": provider_id, "error": str(exc)})
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state()
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Provider switched"))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_set_fallback_provider",
    title="Set Fallback Provider",
    meta=APP_ONLY_META,
)
def app_set_fallback_provider(provider_id: str = "") -> CallToolResult:
    """App-only tool to configure or clear fallback_provider for automatic non-resume failover."""
    try:
        set_fallback_provider(provider_id)
        debug_log("mcp", "app_set_fallback_provider", {"provider_id": provider_id})
    except ValueError as exc:
        debug_log("mcp", "app_set_fallback_provider_error", {"provider_id": provider_id, "error": str(exc)})
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state()
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Fallback switched"))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_set_role_provider",
    title="Set Role Provider Routing",
    meta=APP_ONLY_META,
)
def app_set_role_provider(role: str, provider_id: str = "") -> CallToolResult:
    """App-only tool to bind or clear a role-specific provider override."""
    try:
        set_role_provider(role, provider_id)
        debug_log("mcp", "app_set_role_provider", {"role": role, "provider_id": provider_id})
    except ValueError as exc:
        debug_log("mcp", "app_set_role_provider_error", {"role": role, "provider_id": provider_id, "error": str(exc)})
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state()
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Role routing updated"))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_upsert_provider",
    title="Save Provider Configuration",
    meta=APP_ONLY_META,
)
def app_upsert_provider(
    provider_id: str,
    config: dict[str, Any],
    api_key: str | None = None,
    model_price: dict[str, Any] | None = None,
) -> CallToolResult:
    """App-only tool to upsert a provider, optionally store its API key in .env, and override model pricing."""
    try:
        saved_all = upsert_provider(provider_id, config)
        pid = provider_id.strip().lower()
        saved_entry = saved_all.get("providers", {}).get(pid, {})
        key_env = str(saved_entry.get("api_key_env") or "").strip().upper()
        if api_key and api_key.strip() and key_env:
            set_env_secret(key_env, api_key.strip())
        saved_model = str(saved_entry.get("model") or "").strip()
        if isinstance(model_price, dict) and saved_model:
            cur_pricing = load_pricing()
            existing_entry = dict(cur_pricing.get("models", {}).get(saved_model) or {})
            price_payload = {
                "currency": str(model_price.get("currency") or existing_entry.get("currency") or "USD").upper(),
                "input_per_1m": float(model_price.get("input_per_1m", existing_entry.get("input_per_1m", 0.0))),
                "cache_read_per_1m": float(model_price.get("cache_read_per_1m", existing_entry.get("cache_read_per_1m", 0.0))),
                "cache_write_per_1m": float(model_price.get("cache_write_per_1m", existing_entry.get("cache_write_per_1m", 0.0))),
                "output_per_1m": float(model_price.get("output_per_1m", existing_entry.get("output_per_1m", 0.0))),
            }
            cur_pricing.setdefault("models", {})[saved_model] = price_payload
            save_pricing(cur_pricing)
        debug_log("mcp", "app_upsert_provider", {"provider_id": pid, "adapter": saved_entry.get("adapter"), "model": saved_model, "api_key_updated": bool(api_key and api_key.strip()), "price_updated": bool(isinstance(model_price, dict) and saved_model)})
    except ValueError as exc:
        debug_log("mcp", "app_upsert_provider_error", {"provider_id": provider_id, "error": str(exc)})
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state()
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Provider saved", provider_id=provider_id))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_delete_provider",
    title="Delete Provider",
    meta=APP_ONLY_META,
)
def app_delete_provider(provider_id: str) -> CallToolResult:
    """App-only tool to delete a non-active provider."""
    try:
        delete_provider(provider_id)
        debug_log("mcp", "app_delete_provider", {"provider_id": provider_id})
    except ValueError as exc:
        debug_log("mcp", "app_delete_provider_error", {"provider_id": provider_id, "error": str(exc)})
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state()
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Provider deleted", provider_id=provider_id))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_update_pricing",
    title="Save Pricing Config",
    meta=APP_ONLY_META,
)
def app_update_pricing(
    display_currency: str,
    usd_to_cny: float,
    models: dict[str, Any],
) -> CallToolResult:
    """App-only tool to update currency, FX rate, and per-1M token model prices."""
    try:
        save_pricing(
            {
                "display_currency": display_currency,
                "usd_to_cny": usd_to_cny,
                "models": models,
            }
        )
    except ValueError as exc:
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state()
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Pricing updated"))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_set_display_currency",
    title="Switch Display Currency",
    meta=APP_ONLY_META,
)
def app_set_display_currency(display_currency: str) -> CallToolResult:
    """App-only tool to switch display currency (CNY/USD)."""
    try:
        set_display_currency(display_currency)
    except ValueError as exc:
        return CallToolResult(content=[TextContent(type="text", text=str(exc))], isError=True)
    state = assemble_dashboard_state()
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Currency switched"))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_sync_pricing",
    title="Sync Online FX & Model Pricing",
    meta=APP_ONLY_META,
)
def app_sync_pricing() -> CallToolResult:
    """App-only tool to refresh live USD/CNY exchange rate and online model pricing."""
    sync_online_pricing()
    state = assemble_dashboard_state()
    debug_log("mcp", "app_sync_pricing", {"models": len(state["pricing"].get("models", {}))})
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Online pricing synced"))],
        structuredContent=state,
    )


@mcp.tool(
    name="app_run_doctor",
    title="Run Environment Test",
    meta=APP_ONLY_META,
)
def app_run_doctor(live: bool = False) -> CallToolResult:
    """App-only tool to run environment diagnostics without exposing secret values."""
    state = assemble_dashboard_state(live_doctor=live)
    debug_log("mcp", "app_run_doctor", {"live": live, "ready": state["doctor"]["ready"], "provider": state["doctor"]["active_provider"]})
    return CallToolResult(
        content=[TextContent(type="text", text=_summary_text(state, "Environment test finished"))],
        structuredContent=state,
    )


if __name__ == "__main__":
    mcp.run()
