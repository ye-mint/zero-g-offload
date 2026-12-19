"""Single-source policy enforcement and daily quota calculation shared across CLI, ACP, and MCP."""

from __future__ import annotations

from typing import Any

from .adapters.base import build_primary_agent_tip, get_recovery_scope


def _effective_tokens(today_usage: dict[str, Any]) -> int:
    if today_usage.get("effective_tokens") is not None:
        return int(today_usage["effective_tokens"])
    return int(today_usage.get("input_tokens") or 0) + int(today_usage.get("output_tokens") or 0)


def compute_remaining_quota(policy: dict[str, Any], today_usage: dict[str, Any]) -> dict[str, Any]:
    """Compute remaining daily quota across active mode and call cap (None means unlimited)."""
    limit_mode = str(policy.get("daily_limit_mode") or "cost").strip().lower()
    if limit_mode not in ("tokens", "cost"):
        limit_mode = "cost"

    daily_token_limit = int(policy.get("daily_token_limit", 0))
    daily_call_limit = int(policy.get("daily_call_limit", 0))
    daily_cost_limit = float(policy.get("daily_cost_limit_cny", 0.0))

    calls = int(today_usage.get("calls") or 0)
    cost_cny = float(today_usage.get("cost_cny") or 0.0)
    eff_tokens = _effective_tokens(today_usage)

    return {
        "daily_limit_mode": limit_mode,
        "remaining_calls": max(0, daily_call_limit - calls) if daily_call_limit > 0 else None,
        "remaining_cost_cny": round(max(0.0, daily_cost_limit - cost_cny), 6) if daily_cost_limit > 0 else None,
        "remaining_tokens": max(0, daily_token_limit - eff_tokens) if daily_token_limit > 0 else None,
    }


def _refusal(error_code: str, limit_type: str, err_msg: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error_code": error_code,
        "limit_type": limit_type,
        "recovery_scope": get_recovery_scope(error_code, limit_type),
        "error_message": err_msg,
        "primary_agent_tip": build_primary_agent_tip(error_code, err_msg, limit_type=limit_type),
    }
    payload.update(extra)
    return payload


def evaluate_policy_guard(
    policy: dict[str, Any],
    today_usage: dict[str, Any],
    *,
    mode: str | None = None,
    task_name: str | None = None,
    task_turns: int = 0,
) -> dict[str, Any] | None:
    """Evaluate all policy & daily quota gates in deterministic order; return None if allowed."""
    if not policy.get("enabled", True):
        return _refusal(
            "POLICY_DISABLED",
            "enabled",
            "策略已禁用子代理调用（policy.enabled=false，触发【插件总开关关闭】）。",
        )

    allowed_modes = policy.get("allowed_modes", ["read-only", "workspace-write", "danger-full-access"])
    if mode is not None and mode not in allowed_modes:
        return _refusal(
            "POLICY_MODE_DENIED",
            "allowed_modes",
            f"权限模式 '{mode}' 不在策略允许列表 {allowed_modes} 内（触发【沙箱权限模式限制】）。",
        )

    max_turns = int(policy.get("max_turns_per_task", 12))
    if task_name is not None and max_turns > 0 and task_turns >= max_turns:
        return _refusal(
            "POLICY_MAX_TURNS_EXCEEDED",
            "max_turns_per_task",
            f"任务 '{task_name}' 已达【单任务最大续接轮次上限】 ({task_turns}/{max_turns})，已触发熔断。",
            task_name=task_name,
            turns=task_turns,
        )

    limit_mode = str(policy.get("daily_limit_mode") or "cost").strip().lower()
    daily_token_limit = int(policy.get("daily_token_limit", 0))
    daily_call_limit = int(policy.get("daily_call_limit", 0))
    daily_cost_limit = float(policy.get("daily_cost_limit_cny", 0.0))

    calls = int(today_usage.get("calls") or 0)
    cost_cny = float(today_usage.get("cost_cny") or 0.0)
    eff_tokens = _effective_tokens(today_usage)

    if limit_mode == "tokens" and daily_token_limit > 0 and eff_tokens >= daily_token_limit:
        return _refusal(
            "POLICY_DAILY_LIMIT_EXCEEDED",
            "daily_token_limit",
            f"已达【每日有效 Token 上限】熔断：今日有效消耗 {eff_tokens:,} tokens "
            f"(input+output，不含缓存) >= 上限 {daily_token_limit:,} tokens。",
        )

    if daily_call_limit > 0 and calls >= daily_call_limit:
        return _refusal(
            "POLICY_DAILY_LIMIT_EXCEEDED",
            "daily_call_limit",
            f"已达【每日调用次数上限】熔断：今日已调用 {calls} 次 >= 上限 {daily_call_limit} 次。",
        )

    if limit_mode == "cost" and daily_cost_limit > 0 and cost_cny >= daily_cost_limit:
        return _refusal(
            "POLICY_DAILY_LIMIT_EXCEEDED",
            "daily_cost_limit_cny",
            f"已达【每日费用上限 (CNY)】熔断：今日预估费用 ¥{cost_cny:.2f} >= 上限 ¥{daily_cost_limit:.2f}。",
        )

    return None
