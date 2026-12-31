"""Unified CLI for the universal subagent orchestration, pricing, and MCP plugin."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import platform
import signal
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .adapters import ExecutionRequest, build_primary_agent_tip, get_adapter, get_recovery_scope
from .config import (
    FRAMEWORK_ROOT,
    apply_policy_preset,
    get_env_key_source,
    load_defaults,
    load_env_vars,
    load_policy,
    load_roles,
    resolve_dsh_for_health,
    resolve_readonly_logs_dir,
    save_policy,
)
from .debug_log import debug_log
from .io_utils import CancellationEvent, atomic_write_text, file_lock
from .policy_guard import compute_remaining_quota, evaluate_policy_guard
from .pricing import calculate_cost, load_pricing, save_pricing, sync_online_pricing
from .prompts import build_prompt
from .providers import (
    build_mcp_client_configs,
    get_fallback_provider,
    get_provider,
    is_local_free_provider,
    list_providers_with_status,
    load_providers,
    set_active_provider,
    set_fallback_provider,
    set_role_provider,
)
from .state import TaskStateStore
from .telemetry import (
    append_usage_record,
    detect_conversation_meta,
    import_from_dsh_logs,
    load_today_usage,
    load_usage_summary,
)

_STDERR_LOCK = threading.Lock()
_FAILOVER_ELIGIBLE_CODES = {
    "SUBAGENT_UNREACHABLE",
    "DSH_NOT_FOUND",
    "CLI_NOT_FOUND",
    "HTTP_429",
    "HTTP_500",
    "HTTP_502",
    "HTTP_503",
    "HTTP_504",
}


def try_failover_execute(
    *,
    exec_result: Any,
    req: ExecutionRequest,
    provider_id: str,
    provider_cfg: dict[str, Any],
    env: dict[str, str],
    is_resume: bool,
    explicit_model: str | None,
    fallback_override: str | None = None,
    providers_file: str | None = None,
    cancel_event: threading.Event | None = None,
    component: str = "cli",
) -> tuple[Any, str, dict[str, Any], str | None]:
    """Attempt one non-resume failover to fallback_provider on transient/availability errors."""
    if is_resume or req.session_id:
        return exec_result, provider_id, provider_cfg, None
    if cancel_event is not None and cancel_event.is_set():
        return exec_result, provider_id, provider_cfg, None
    if exec_result.status == "ok" or exec_result.error_code not in _FAILOVER_ELIGIBLE_CODES:
        return exec_result, provider_id, provider_cfg, None

    candidate: tuple[str, dict[str, Any]] | None = None
    if fallback_override and fallback_override.strip():
        try:
            candidate = get_provider(fallback_override.strip(), providers_file=providers_file)
        except ValueError:
            candidate = None
    else:
        candidate = get_fallback_provider(providers_file=providers_file)

    if candidate is None:
        return exec_result, provider_id, provider_cfg, None
    fb_id, fb_cfg = candidate
    if fb_id == provider_id:
        return exec_result, provider_id, provider_cfg, None

    try:
        fb_adapter = get_adapter(str(fb_cfg.get("adapter") or "dsh"))
        fb_health = fb_adapter.check_health(fb_cfg, env)
    except Exception:  # noqa: BLE001
        return exec_result, provider_id, provider_cfg, None
    if not fb_health.get("ready"):
        return exec_result, provider_id, provider_cfg, None

    debug_log(
        component,
        "provider_failover",
        {"from": provider_id, "to": fb_id, "reason": exec_result.error_code},
    )
    fb_req = ExecutionRequest(
        workdir=req.workdir,
        prompt=req.prompt,
        mode=req.mode,
        add_dirs=list(req.add_dirs),
        patch_paths=list(req.patch_paths),
        session_id=None,
        log_dir=req.log_dir,
        timeout=req.timeout,
        idle_timeout=req.idle_timeout,
        max_chars=req.max_chars,
        env_file_path=req.env_file_path,
        task_name=req.task_name,
        role=req.role,
        model_override=None if not explicit_model else str(fb_cfg.get("model") or explicit_model),
        on_session_id=req.on_session_id,
        on_progress=req.on_progress,
        cancel_event=req.cancel_event,
        raw_task_text=req.raw_task_text,
        role_cfg=req.role_cfg,
        raw_prompt=req.raw_prompt,
    )
    fb_result = fb_adapter.execute(fb_req, fb_cfg, env)
    return fb_result, fb_id, fb_cfg, provider_id


def _emit_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _emit_result(payload: dict[str, Any], output_file: str | None = None) -> None:
    if output_file:
        out_path = Path(output_file).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _emit_json(payload)


def _readonly_state_path(workdir: Path, defaults: dict[str, Any]) -> Path:
    digest = hashlib.sha256(str(workdir.resolve()).encode("utf-8")).hexdigest()[:16]
    ro_base = resolve_readonly_logs_dir().parent / "readonly_states"
    return ro_base / f"{digest}_{defaults.get('state_file_name', '.zero-g-state.json').lstrip('.')}"


def _resolve_state_and_log_paths(
    workdir: Path,
    mode: str,
    defaults: dict[str, Any],
    *,
    explicit_state_file: str | None,
    explicit_log_dir: str | None,
) -> tuple[Path, Path]:
    """Resolve state_path and log_dir, isolating read-only workdirs from stray writes."""
    state_name = str(defaults.get("state_file_name", ".zero-g-state.json"))
    log_name = str(defaults.get("log_dir_name", ".zero-g-logs"))

    if explicit_log_dir:
        log_dir = Path(explicit_log_dir).expanduser().resolve()
    elif mode == "read-only":
        log_dir = resolve_readonly_logs_dir()
    else:
        log_dir = workdir / log_name

    if explicit_state_file:
        state_path = Path(explicit_state_file).expanduser().resolve()
    elif mode == "read-only":
        state_path = (log_dir / state_name) if explicit_log_dir else _readonly_state_path(workdir, defaults)
    else:
        state_path = workdir / state_name

    return state_path, log_dir


def _candidate_state_paths(
    workdir: Path,
    defaults: dict[str, Any],
    *,
    explicit_state_file: str | None,
    explicit_log_dir: str | None,
) -> list[Path]:
    if explicit_state_file:
        return [Path(explicit_state_file).expanduser().resolve()]
    state_name = str(defaults.get("state_file_name", ".zero-g-state.json"))
    candidates: list[Path] = []
    if explicit_log_dir:
        candidates.append(Path(explicit_log_dir).expanduser().resolve() / state_name)
    candidates.append(workdir / state_name)
    candidates.append(_readonly_state_path(workdir, defaults))
    return candidates


def _read_task_text(task: str | None, task_file: str | None) -> tuple[str | None, str | None]:
    if task_file:
        path = Path(task_file)
        if not path.is_file():
            return None, f"任务文件不存在: {path}"
        content = path.read_text(encoding="utf-8")
        if not content.strip():
            return None, f"任务文件为空: {path}"
        return content, None

    if not task or not task.strip():
        return None, "任务内容不能为空"
    return task, None


def _add_common_exec_args(parser: argparse.ArgumentParser, defaults: dict[str, Any]) -> None:
    parser.add_argument("--workdir", default=".", help="Working directory for subagent execution.")
    task_group = parser.add_mutually_exclusive_group(required=True)
    task_group.add_argument("--task", help="Inline task description text.")
    task_group.add_argument("--task-file", help="Path to a UTF-8 task spec file.")
    parser.add_argument("--provider", help="Provider ID from config/providers.json.")
    parser.add_argument("--fallback-provider", help="Optional fallback provider ID for non-resume failover.")
    parser.add_argument("--model", help="Override model name for this run.")
    parser.add_argument("--conversation-id", help="Bind usage record to a conversation ID.")
    parser.add_argument(
        "--mode",
        choices=["read-only", "workspace-write", "danger-full-access"],
        help="Override permission preset.",
    )
    parser.add_argument(
        "--add-dir",
        action="append",
        default=[],
        help="Additional writable directory passed to dsh (repeatable).",
    )
    parser.add_argument(
        "--patch",
        action="append",
        default=[],
        help="Extra cordis patch YAML passed to dsh (repeatable).",
    )
    parser.add_argument("--log-dir", help="Override directory for logs.")
    parser.add_argument("--state-file", help="Override path for task session state JSON.")
    parser.add_argument("--output-file", help="Write full JSON result to this UTF-8 file.")
    parser.add_argument(
        "--save-message-to",
        help="Save full untruncated final_message to this UTF-8 markdown/text file.",
    )
    parser.add_argument(
        "--progress",
        action="store_true",
        help="Emit compact per-step progress heartbeats to stderr while running.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="Subprocess or HTTP timeout in seconds (defaults to policy max_call_duration_sec).",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=int(defaults.get("max_chars", 2500)),
        help="Max characters for final_message in stdout JSON.",
    )
    parser.add_argument(
        "--raw-prompt",
        action="store_true",
        help="Send task text without prepending protocol or role instructions.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate policy, quota, mode, and provider readiness without executing the subagent.",
    )
    parser.add_argument("--env-file", help="Custom .env file path.")
    parser.add_argument("--policy-file", help="Custom policy.json file path.")
    parser.add_argument("--telemetry-file", help="Custom telemetry JSONL file path.")
    parser.add_argument("--providers-file", help="Custom providers.json file path.")
    parser.add_argument("--pricing-file", help="Custom pricing.json file path.")


def build_doctor_report(
    *,
    env_file: str | None = None,
    policy_file: str | None = None,
    telemetry_file: str | None = None,
    providers_file: str | None = None,
    pricing_file: str | None = None,
    live: bool = False,
    defaults: dict[str, Any] | None = None,
    pricing_cfg: dict[str, Any] | None = None,
    today_usage: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int]:
    """Assemble environment, active provider, key, policy, and today's cost status."""
    env, _api_key_source, env_path = load_env_vars(env_file)
    policy = load_policy(policy_file=policy_file)

    active_pid, active_cfg = get_provider(providers_file=providers_file)
    adapter_type = str(active_cfg.get("adapter") or "dsh")
    adapter = get_adapter(adapter_type)
    provider_health = adapter.check_health(active_cfg, env)
    dsh_bin = provider_health.get("binary") if adapter_type == "dsh" else resolve_dsh_for_health(env)

    key_env = str(
        active_cfg.get("api_key_env")
        or ("DEEPSEEK_API_KEY" if adapter_type == "dsh" else "")
    ).strip()
    active_key_configured = bool(env.get(key_env, "").strip()) if key_env else True
    key_source = get_env_key_source(key_env, env_file)

    if pricing_cfg is None:
        pricing_cfg = load_pricing(pricing_file=pricing_file)
    if today_usage is None:
        today_usage = load_today_usage(telemetry_file, pricing_cfg=pricing_cfg)

    policy_block = evaluate_policy_guard(policy, today_usage)
    remaining_quota = compute_remaining_quota(policy, today_usage)

    ready = bool(provider_health.get("ready") and policy_block is None)

    report: dict[str, Any] = {
        "status": "ok" if ready else "warning",
        "ready": ready,
        "framework_root": str(FRAMEWORK_ROOT),
        "python_version": platform.python_version(),
        "dsh_bin": dsh_bin,
        "env_file": str(env_path),
        "env_file_exists": env_path.is_file(),
        "active_provider": active_pid,
        "active_adapter": adapter_type,
        "active_model": active_cfg.get("model"),
        "provider_health": provider_health,
        "api_key": {
            "env_name": key_env,
            "configured": active_key_configured,
            "source": key_source,
        },
        "policy": policy,
        "today_usage": today_usage,
        "remaining_quota": remaining_quota,
    }

    if policy_block is not None:
        report["policy_block"] = policy_block
        report["next_step"] = policy_block["error_message"]
    elif not provider_health.get("ready"):
        report["next_step"] = (
            f"当前激活供应商 '{active_pid}' 未就绪：请检查 {env_path} 中 {key_env or '密钥'} 或二进制命令。"
        )

    if live:
        if policy_block is not None:
            report["live_check"] = {
                "status": "error",
                "error_code": policy_block["error_code"],
                "error_message": policy_block["error_message"],
            }
            return report, 1
        if not provider_health.get("ready"):
            report["live_check"] = {
                "status": "error",
                "error_code": "PROVIDER_NOT_READY",
                "error_message": report.get("next_step") or "供应商未就绪",
            }
            return report, 1
        with tempfile.TemporaryDirectory() as tmp:
            req = ExecutionRequest(
                workdir=Path(tmp),
                prompt="只回复三个字：已就绪",
                mode="read-only",
                log_dir=Path(tmp) / "logs",
                timeout=25,
                idle_timeout=25,
                max_chars=200,
                env_file_path=env_path,
                task_name="doctor-live",
                role="researcher",
                max_output_tokens=32,
                enable_tools=False,
            )
            live_res = adapter.execute(req, active_cfg, env)
            live_usage = live_res.usage.to_dict()
            live_cost = calculate_cost(
                live_usage,
                model=str(active_cfg.get("model") or "deepseek-flash"),
                pricing_cfg=pricing_cfg,
                is_local_free=is_local_free_provider(active_cfg, active_pid),
            )
            report["live_check"] = {
                "status": live_res.status,
                "session_id": live_res.session_id,
                "final_message": live_res.final_message,
                "usage": live_usage,
                "cost": live_cost,
                "error_code": live_res.error_code,
                "error_message": live_res.error_message,
            }
            report["ready"] = live_res.status == "ok"
            report["status"] = "ok" if report["ready"] else "error"

    return report, (0 if report["ready"] else 1)


def cmd_doctor(args: argparse.Namespace, defaults: dict[str, Any]) -> int:
    report, code = build_doctor_report(
        env_file=args.env_file,
        policy_file=args.policy_file,
        telemetry_file=args.telemetry_file,
        providers_file=args.providers_file,
        pricing_file=args.pricing_file,
        live=args.live,
        defaults=defaults,
    )
    _emit_json(report)
    return code


def cmd_roles(_args: argparse.Namespace) -> int:
    roles = load_roles()
    _emit_json({"status": "ok", "roles": roles})
    return 0


def cmd_providers(args: argparse.Namespace) -> int:
    try:
        activate_id = getattr(args, "activate", None)
        if activate_id:
            set_active_provider(activate_id, providers_file=args.providers_file)

        fallback_arg = getattr(args, "set_fallback", None)
        if fallback_arg is not None:
            fb_val = "" if fallback_arg.strip().lower() in ("none", "clear", "") else fallback_arg.strip()
            set_fallback_provider(fb_val, providers_file=args.providers_file)

        for binding in getattr(args, "bind_role", None) or []:
            if "=" not in binding:
                raise ValueError(f"--bind-role 格式应为 role=provider_id（或 role=none），收到: '{binding}'")
            r_name, p_id = binding.split("=", 1)
            set_role_provider(r_name.strip(), p_id.strip(), providers_file=args.providers_file)
    except ValueError as exc:
        _emit_json({"status": "error", "error_code": "INVALID_PROVIDER_OP", "error_message": str(exc)})
        return 2

    env, _source, _env_path = load_env_vars(args.env_file)
    raw_data = load_providers(providers_file=args.providers_file)
    active_pid, items = list_providers_with_status(
        env,
        providers_file=args.providers_file,
    )
    _emit_json(
        {
            "status": "ok",
            "active_provider": active_pid,
            "fallback_provider": str(raw_data.get("fallback_provider") or ""),
            "role_providers": dict(raw_data.get("role_providers") or {}),
            "providers": items,
        }
    )
    return 0


def cmd_policy(args: argparse.Namespace) -> int:
    try:
        preset = getattr(args, "preset", None)
        if preset:
            policy = apply_policy_preset(preset, policy_file=args.policy_file)
        else:
            policy = load_policy(policy_file=args.policy_file)

        mutated = False
        if getattr(args, "enable", False):
            policy["enabled"] = True
            mutated = True
        elif getattr(args, "disable", False):
            policy["enabled"] = False
            mutated = True

        for arg_name, field_name in (
            ("delegation_mode", "delegation_mode"),
            ("permission_mode", "permission_mode"),
            ("limit_mode", "daily_limit_mode"),
            ("daily_cost", "daily_cost_limit_cny"),
            ("daily_tokens", "daily_token_limit"),
            ("daily_calls", "daily_call_limit"),
            ("max_turns", "max_turns_per_task"),
        ):
            val = getattr(args, arg_name, None)
            if val is not None:
                policy[field_name] = val
                mutated = True

        if mutated:
            policy = save_policy(policy, policy_file=args.policy_file)
    except ValueError as exc:
        _emit_json({"status": "error", "error_code": "INVALID_POLICY", "error_message": str(exc)})
        return 2

    _emit_json({"status": "ok", "policy": policy})
    return 0


def cmd_pricing(args: argparse.Namespace) -> int:
    set_model = getattr(args, "set_model", None)
    if getattr(args, "sync", False):
        cfg = sync_online_pricing(pricing_file=args.pricing_file)
    else:
        cfg = load_pricing(pricing_file=args.pricing_file, include_cached_rate=not set_model)

    if set_model:
        try:
            existing = dict(cfg.get("models", {}).get(set_model) or {})
            entry = {
                "currency": (getattr(args, "currency", None) or existing.get("currency") or "USD").upper(),
                "input_per_1m": float(args.input_price) if args.input_price is not None else float(existing.get("input_per_1m", 0.0)),
                "cache_read_per_1m": float(args.cache_read_price) if args.cache_read_price is not None else float(existing.get("cache_read_per_1m", 0.0)),
                "cache_write_per_1m": float(args.cache_write_price) if args.cache_write_price is not None else float(existing.get("cache_write_per_1m", 0.0)),
                "output_per_1m": float(args.output_price) if args.output_price is not None else float(existing.get("output_per_1m", 0.0)),
            }
            cfg.setdefault("models", {})[set_model.strip()] = entry
            save_pricing(cfg, pricing_file=args.pricing_file)
            cfg = load_pricing(pricing_file=args.pricing_file)
        except ValueError as exc:
            _emit_json({"status": "error", "error_code": "INVALID_PRICING", "error_message": str(exc)})
            return 2

    _emit_json({"status": "ok", **cfg})
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    pricing_cfg = load_pricing(pricing_file=args.pricing_file)
    summary = load_usage_summary(args.telemetry_file, pricing_cfg=pricing_cfg)
    _emit_json({"status": "ok", **summary})
    return 0


def cmd_export_mcp_config(args: argparse.Namespace) -> int:
    configs = build_mcp_client_configs()
    if args.config_only:
        if args.host == "all":
            _emit_json({"status": "error", "error_message": "--config-only requires one --host"})
            return 2
        host = configs["hosts"][args.host]
        if "toml" in host:
            print(host["toml"], end="")
        else:
            print(json.dumps(host["config"], ensure_ascii=False, indent=2))
        return 0
    if args.host == "all":
        _emit_json({"status": "ok", **configs})
        return 0
    host_data = configs["hosts"].get(args.host)
    if not host_data:
        _emit_json({"status": "error", "error_message": f"未知宿主类型: {args.host}"})
        return 2
    _emit_json({"status": "ok", "host": args.host, **host_data})
    return 0


def cmd_tasks(args: argparse.Namespace, defaults: dict[str, Any]) -> int:
    workdir = Path(args.workdir).resolve()
    candidates = _candidate_state_paths(
        workdir,
        defaults,
        explicit_state_file=getattr(args, "state_file", None),
        explicit_log_dir=getattr(args, "log_dir", None),
    )
    state_path = next((p for p in candidates if p.is_file()), candidates[0])
    store = TaskStateStore(state_path)
    _emit_json(
        {
            "status": "ok",
            "workdir": str(workdir),
            "state_file": str(state_path),
            "tasks": store.list_tasks(),
        }
    )
    return 0


def _run_single_delegation(
    args: argparse.Namespace,
    defaults: dict[str, Any],
    *,
    is_resume: bool,
    emit_output: bool = True,
    cancel_event: threading.Event | None = None,
) -> tuple[int, dict[str, Any]]:
    output_file: str | None = getattr(args, "output_file", None)

    def _finish(rc: int, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if emit_output:
            _emit_result(payload, output_file)
        elif output_file:
            out_path = Path(output_file).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return rc, payload

    workdir = Path(args.workdir).resolve()
    if not workdir.is_dir():
        return _finish(
            2,
            {
                "status": "error",
                "error_code": "INVALID_WORKDIR",
                "error_message": f"工作目录不存在: {workdir}",
            },
        )

    task_text, task_err = _read_task_text(args.task, args.task_file)
    if task_err or task_text is None:
        return _finish(
            2,
            {
                "status": "error",
                "error_code": "INVALID_TASK",
                "error_message": task_err or "任务无效",
            },
        )

    roles = load_roles()
    task_name: str | None = getattr(args, "task_name", None)
    explicit_state = getattr(args, "state_file", None)
    explicit_log_dir = getattr(args, "log_dir", None)
    candidates = _candidate_state_paths(
        workdir,
        defaults,
        explicit_state_file=explicit_state,
        explicit_log_dir=explicit_log_dir,
    )

    saved_entry: dict[str, Any] | None = None
    matched_state_path: Path | None = None
    if task_name:
        for cand_path in candidates:
            cand_entry = TaskStateStore(cand_path).get(task_name)
            if cand_entry:
                saved_entry = cand_entry
                matched_state_path = cand_path
                break

    session_id: str | None = None
    role_arg = getattr(args, "role", None)
    role_name = role_arg or str(defaults.get("default_role", "coder"))

    if is_resume:
        session_id = getattr(args, "session_id", None)
        if not session_id and task_name:
            if not saved_entry or not saved_entry.get("session_id"):
                return _finish(
                    2,
                    {
                        "status": "error",
                        "error_code": "TASK_NOT_FOUND",
                        "error_message": f"未在 {[str(p) for p in candidates]} 找到任务 '{task_name}' 的 session_id",
                    },
                )
            session_id = str(saved_entry["session_id"])
            role_name = role_arg or str(saved_entry.get("role") or role_name)
    elif getattr(args, "session_id", None):
        session_id = args.session_id
        is_resume = True

    if role_name not in roles:
        return _finish(
            2,
            {
                "status": "error",
                "error_code": "UNKNOWN_ROLE",
                "error_message": f"未知角色 '{role_name}'，可用角色: {', '.join(roles.keys())}",
            },
        )

    role_cfg = roles[role_name]
    saved_mode = str(saved_entry.get("mode")) if saved_entry and saved_entry.get("mode") else None
    mode = args.mode or saved_mode or role_cfg.get("mode") or str(defaults.get("default_mode", "workspace-write"))

    state_path, log_dir = _resolve_state_and_log_paths(
        workdir,
        mode,
        defaults,
        explicit_state_file=explicit_state,
        explicit_log_dir=explicit_log_dir,
    )
    if is_resume and matched_state_path is not None and not explicit_state:
        state_path = matched_state_path
    store = TaskStateStore(state_path)

    policy = load_policy(policy_file=args.policy_file)
    saved_turns = 0
    if task_name:
        saved_state = store.get(task_name)
        if saved_state:
            saved_turns = int(saved_state.get("turns", 0))

    pricing_cfg = load_pricing(pricing_file=args.pricing_file)
    today_summary = load_today_usage(args.telemetry_file, pricing_cfg=pricing_cfg)

    policy_block = evaluate_policy_guard(
        policy,
        today_summary,
        mode=mode,
        task_name=task_name,
        task_turns=saved_turns,
    )
    if policy_block is not None:
        debug_log(
            "cli",
            "policy_blocked",
            {
                "code": policy_block.get("error_code"),
                "limit_type": policy_block.get("limit_type"),
                "role": role_name,
                "mode": mode,
            },
        )
        return _finish(2, {"status": "error", **policy_block})

    try:
        provider_id, provider_cfg = get_provider(
            args.provider,
            role=role_name,
            providers_file=args.providers_file,
        )
        adapter = get_adapter(str(provider_cfg.get("adapter") or "dsh"))
    except ValueError as exc:
        debug_log("cli", "invalid_provider", {"provider": args.provider, "error": str(exc)})
        return _finish(
            2,
            {
                "status": "error",
                "error_code": "INVALID_PROVIDER",
                "recovery_scope": "session",
                "error_message": str(exc),
                "primary_agent_tip": build_primary_agent_tip("INVALID_PROVIDER", str(exc)),
            },
        )

    model_name = str(args.model or provider_cfg.get("model") or "deepseek-flash")
    is_local_free = is_local_free_provider(provider_cfg, provider_id)
    policy_max_dur = int(policy.get("max_call_duration_sec", 600))
    call_timeout = int(args.timeout) if args.timeout is not None else (policy_max_dur if policy_max_dur > 0 else int(defaults.get("timeout_sec", 600)))
    if policy_max_dur > 0 and (call_timeout <= 0 or call_timeout > policy_max_dur):
        call_timeout = policy_max_dur
    idle_timeout = int(policy.get("idle_timeout_sec", 180))

    prompt = build_prompt(
        task_text,
        role_cfg=role_cfg,
        is_resume=is_resume,
        raw_prompt=args.raw_prompt,
        mode=mode,
    )

    env, _source, env_path = load_env_vars(args.env_file)

    if getattr(args, "dry_run", False):
        provider_health = adapter.check_health(provider_cfg, env)
        is_ready = bool(provider_health.get("ready"))
        return _finish(
            0 if is_ready else 1,
            {
                "status": "ok" if is_ready else "warning",
                "dry_run": True,
                "ready": is_ready,
                "policy_passed": True,
                "provider_id": provider_id,
                "adapter": str(provider_cfg.get("adapter") or "dsh"),
                "model": model_name,
                "is_local_free": is_local_free,
                "role": role_name,
                "mode": mode,
                "task_name": task_name or "ad-hoc",
                "session_id": session_id,
                "timeout": call_timeout,
                "idle_timeout": idle_timeout,
                "workdir": str(workdir),
                "state_file": str(state_path),
                "log_dir": str(log_dir),
                "estimated_prompt_chars": len(prompt),
                "estimated_prompt_tokens": max(1, (len(prompt) + 3) // 4),
                "provider_health": provider_health,
            },
        )

    debug_log(
        "cli",
        "delegation_start",
        {
            "is_resume": is_resume,
            "provider_id": provider_id,
            "adapter": provider_cfg.get("adapter"),
            "model": model_name,
            "role": role_name,
            "mode": mode,
            "timeout": call_timeout,
            "idle_timeout": idle_timeout,
            "task_name": task_name or "ad-hoc",
        },
    )

    own_cancel = cancel_event is None
    active_cancel_event = cancel_event or CancellationEvent()
    prev_handlers: dict[int, Any] = {}
    if own_cancel and threading.current_thread() is threading.main_thread():
        def _handle_sig(_signum: int, _frame: Any) -> None:
            active_cancel_event.set()

        for sig in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
            if sig is not None:
                try:
                    prev_handlers[sig] = signal.getsignal(sig)
                    signal.signal(sig, _handle_sig)
                except (OSError, ValueError):
                    pass

    def _on_session_id(sid: str, log_path_str: str) -> None:
        if task_name:
            store.upsert_session(
                task_name=task_name,
                session_id=sid,
                role=role_name,
                mode=mode,
                last_log=log_path_str,
            )

    def _on_progress(step: int, elapsed: float, live_eff: int) -> None:
        if getattr(args, "progress", False):
            with _STDERR_LOCK:
                sys.stderr.write(
                    f"[zero-g] task={task_name or 'ad-hoc'} step={step} elapsed={elapsed}s eff_tokens={live_eff}\n"
                )
                sys.stderr.flush()

    req = ExecutionRequest(
        workdir=workdir,
        prompt=prompt,
        mode=mode,
        add_dirs=args.add_dir,
        patch_paths=args.patch,
        session_id=session_id,
        log_dir=log_dir,
        timeout=call_timeout,
        idle_timeout=idle_timeout,
        max_chars=args.max_chars,
        env_file_path=env_path,
        task_name=task_name,
        role=role_name,
        model_override=args.model,
        on_session_id=_on_session_id if task_name else None,
        on_progress=_on_progress if getattr(args, "progress", False) else None,
        cancel_event=active_cancel_event,
        raw_task_text=task_text,
        role_cfg=dict(role_cfg),
        raw_prompt=bool(args.raw_prompt),
    )
    failover_from: str | None = None
    try:
        exec_result = adapter.execute(req, provider_cfg, env)
        exec_result, provider_id, provider_cfg, failover_from = try_failover_execute(
            exec_result=exec_result,
            req=req,
            provider_id=provider_id,
            provider_cfg=provider_cfg,
            env=env,
            is_resume=is_resume,
            explicit_model=args.model,
            fallback_override=getattr(args, "fallback_provider", None),
            providers_file=args.providers_file,
            cancel_event=active_cancel_event,
            component="cli",
        )
        if failover_from:
            model_name = str(provider_cfg.get("model") or model_name)
            is_local_free = is_local_free_provider(provider_cfg, provider_id)
    finally:
        for sig, handler in prev_handlers.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass

    result = exec_result.to_dict()
    if result.get("status") != "ok":
        if not result.get("recovery_scope"):
            result["recovery_scope"] = get_recovery_scope(
                str(result.get("error_code") or "SUBAGENT_ERROR"),
                result.get("limit_type"),
            )
        if not result.get("primary_agent_tip"):
            result["primary_agent_tip"] = build_primary_agent_tip(
                str(result.get("error_code") or "SUBAGENT_ERROR"),
                str(result.get("error_message") or ""),
                limit_type=result.get("limit_type"),
            )
    cost_info = calculate_cost(
        result["usage"],
        model=model_name,
        pricing_cfg=pricing_cfg,
        is_local_free=is_local_free,
    )
    result["provider_id"] = provider_id
    result["model"] = model_name
    result["role"] = role_name
    result["mode"] = mode
    result["cost"] = cost_info
    if failover_from:
        result["failover_from"] = failover_from

    save_msg_to = getattr(args, "save_message_to", None)
    if save_msg_to:
        msg_path = Path(save_msg_to).expanduser().resolve()
        msg_path.parent.mkdir(parents=True, exist_ok=True)
        full_msg = exec_result.full_final_message or exec_result.final_message or ""
        msg_path.write_text(full_msg, encoding="utf-8")
        result["saved_message_file"] = str(msg_path)

    if task_name and result.get("log_file"):
        state_entry = store.record_run(
            task_name=task_name,
            session_id=result.get("session_id"),
            role=role_name,
            mode=mode,
            status=result["status"],
            last_log=result["log_file"],
        )
        result["task_name"] = task_name
        result["turns"] = state_entry["turns"]
        result["state_file"] = str(state_path)

    if result.get("log_file"):
        conv_id, conv_label = detect_conversation_meta(
            workdir,
            args.conversation_id,
            extra_search_dirs=[log_dir],
        )
        record_payload: dict[str, Any] = {
            "conversation_id": conv_id,
            "conversation_label": conv_label,
            "provider_id": provider_id,
            "model": model_name,
            "is_local_free": is_local_free,
            "session_id": result.get("session_id"),
            "workdir": str(workdir),
            "task_name": task_name or "ad-hoc",
            "role": role_name,
            "mode": mode,
            "status": result["status"],
            "steps": int(result.get("steps") or 0),
            "duration_sec": float(result.get("duration_sec") or 0.0),
            "usage": result.get("usage") or {},
            "cost": cost_info,
            "log_file": result["log_file"],
        }
        if failover_from:
            record_payload["failover_from"] = failover_from
        if result.get("error_code"):
            record_payload["error_code"] = result["error_code"]
        append_usage_record(record_payload, telemetry_file=args.telemetry_file)

    debug_log(
        "cli",
        "delegation_end",
        {
            "provider_id": provider_id,
            "model": model_name,
            "status": result.get("status"),
            "duration_sec": result.get("duration_sec"),
            "steps": result.get("steps"),
            "total_tokens": (result.get("usage") or {}).get("total_tokens", 0),
        },
    )
    return _finish(0 if result["status"] == "ok" else 1, result)


def _execute_delegation(
    args: argparse.Namespace,
    defaults: dict[str, Any],
    *,
    is_resume: bool,
) -> int:
    rc, _payload = _run_single_delegation(args, defaults, is_resume=is_resume, emit_output=True)
    return rc


def cmd_import_logs(args: argparse.Namespace) -> int:
    logs_dir = Path(args.logs_dir).expanduser().resolve()
    if not logs_dir.is_dir():
        _emit_json(
            {
                "status": "error",
                "error_code": "INVALID_LOGS_DIR",
                "error_message": f"日志目录不存在: {logs_dir}",
            }
        )
        return 2
    count = import_from_dsh_logs(logs_dir, telemetry_file=args.telemetry_file)
    _emit_json({"status": "ok", "logs_dir": str(logs_dir), "imported": count})
    return 0


def cmd_gc(args: argparse.Namespace, defaults: dict[str, Any]) -> int:
    max_age_days = float(args.max_age_days)
    if max_age_days < 0:
        _emit_json(
            {
                "status": "error",
                "error_code": "INVALID_ARGUMENT",
                "error_message": "max-age-days 不能为负数",
            }
        )
        return 2

    dry_run = bool(getattr(args, "dry_run", False))
    cutoff_ts = time.time() - (max_age_days * 86400.0)
    workdir = Path(args.workdir).resolve()
    log_name = str(defaults.get("log_dir_name", ".zero-g-logs"))
    state_name = str(defaults.get("state_file_name", ".zero-g-state.json"))

    log_dirs: list[Path] = []
    ro_logs_dir = resolve_readonly_logs_dir()
    for cand in (workdir / log_name, ro_logs_dir):
        if cand.is_dir():
            log_dirs.append(cand)

    deleted_files = 0
    freed_bytes = 0
    scanned_dirs = [str(d) for d in log_dirs]

    for ldir in log_dirs:
        candidates = list(ldir.glob("*.jsonl"))
        sess_dir = ldir / "sessions"
        if sess_dir.is_dir():
            candidates.extend(sess_dir.glob("*.json"))
        for fpath in candidates:
            if not fpath.is_file():
                continue
            try:
                st = fpath.stat()
            except OSError:
                continue
            if st.st_mtime < cutoff_ts:
                deleted_files += 1
                freed_bytes += st.st_size
                if not dry_run:
                    try:
                        fpath.unlink()
                    except OSError:
                        pass

    state_candidates = _candidate_state_paths(
        workdir,
        defaults,
        explicit_state_file=getattr(args, "state_file", None),
        explicit_log_dir=None,
    )
    # Also consider readonly_logs state file if present
    ro_state = ro_logs_dir / state_name
    if ro_state not in state_candidates:
        state_candidates.append(ro_state)

    pruned_tasks = 0
    pruned_state_files = 0
    seen_states: set[Path] = set()
    for spath in state_candidates:
        if spath in seen_states or not spath.is_file():
            continue
        seen_states.add(spath)
        try:
            with file_lock(spath):
                raw = json.loads(spath.read_text(encoding="utf-8"))
                tasks = raw.get("tasks") if isinstance(raw, dict) else None
                if not isinstance(tasks, dict):
                    continue
                keep: dict[str, Any] = {}
                removed_here = 0
                for tname, entry in tasks.items():
                    if not isinstance(entry, dict):
                        keep[tname] = entry
                        continue
                    ts_str = str(entry.get("updated_at") or "").strip()
                    is_stale = False
                    if ts_str:
                        try:
                            dt_obj = datetime.fromisoformat(ts_str)
                            if dt_obj.tzinfo is None:
                                dt_obj = dt_obj.astimezone()
                            is_stale = dt_obj.timestamp() < cutoff_ts
                        except ValueError:
                            is_stale = False
                    if is_stale:
                        removed_here += 1
                    else:
                        keep[tname] = entry
                if removed_here > 0:
                    pruned_tasks += removed_here
                    pruned_state_files += 1
                    if not dry_run:
                        raw["tasks"] = keep
                        atomic_write_text(spath, json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
        except (OSError, json.JSONDecodeError, TimeoutError):
            continue

    _emit_json(
        {
            "status": "ok",
            "dry_run": dry_run,
            "max_age_days": max_age_days,
            "scanned_dirs": scanned_dirs,
            "deleted_files": deleted_files,
            "freed_bytes": freed_bytes,
            "pruned_tasks": pruned_tasks,
            "pruned_state_files": pruned_state_files,
        }
    )
    return 0


def cmd_batch(args: argparse.Namespace, defaults: dict[str, Any]) -> int:
    output_file: str | None = getattr(args, "output_file", None)
    spec_path = Path(args.spec).expanduser().resolve()
    if not spec_path.is_file():
        _emit_result(
            {
                "status": "error",
                "error_code": "INVALID_BATCH_SPEC",
                "error_message": f"批处理任务文件不存在: {spec_path}",
            },
            output_file,
        )
        return 2

    try:
        raw_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _emit_result(
            {
                "status": "error",
                "error_code": "INVALID_BATCH_SPEC",
                "error_message": f"批处理 JSON 解析失败: {exc}",
            },
            output_file,
        )
        return 2

    raw_tasks = raw_spec.get("tasks") if isinstance(raw_spec, dict) else raw_spec
    if not isinstance(raw_tasks, list) or not raw_tasks:
        _emit_result(
            {
                "status": "error",
                "error_code": "INVALID_BATCH_SPEC",
                "error_message": "批处理配置必须是非空任务列表或包含非空 tasks 数组的对象",
            },
            output_file,
        )
        return 2

    roles = load_roles()
    seen_names: set[str] = set()
    writable_workdirs: dict[str, str] = {}
    task_namespaces: list[argparse.Namespace] = []

    for idx, item in enumerate(raw_tasks):
        if not isinstance(item, dict):
            _emit_result(
                {
                    "status": "error",
                    "error_code": "INVALID_BATCH_SPEC",
                    "error_message": f"第 {idx} 项任务必须是 JSON 对象",
                },
                output_file,
            )
            return 2

        task_name = str(item.get("task_name") or f"batch-{idx + 1}").strip()
        if task_name in seen_names:
            _emit_result(
                {
                    "status": "error",
                    "error_code": "DUPLICATE_TASK_NAME",
                    "error_message": f"批处理任务名重复: '{task_name}'",
                },
                output_file,
            )
            return 2
        seen_names.add(task_name)

        role_name = str(item.get("role") or defaults.get("default_role", "coder"))
        role_cfg = roles.get(role_name, {})
        mode = item.get("mode") or role_cfg.get("mode") or str(defaults.get("default_mode", "workspace-write"))
        resolved_wd = str(Path(str(item.get("workdir") or ".")).resolve())

        if mode != "read-only" and not getattr(args, "allow_shared_workdir", False):
            if resolved_wd in writable_workdirs:
                other = writable_workdirs[resolved_wd]
                _emit_result(
                    {
                        "status": "error",
                        "error_code": "BATCH_WORKDIR_COLLISION",
                        "error_message": (
                            f"并发可写任务 '{other}' 与 '{task_name}' 共用同一工作目录 '{resolved_wd}'。"
                            "请拆分为独立目录/分支，或显式传入 --allow-shared-workdir。"
                        ),
                    },
                    output_file,
                )
                return 2
            writable_workdirs[resolved_wd] = task_name

        ns = argparse.Namespace(
            workdir=resolved_wd,
            task=item.get("task"),
            task_file=item.get("task_file"),
            provider=item.get("provider") or args.provider,
            fallback_provider=item.get("fallback_provider") or getattr(args, "fallback_provider", None),
            model=item.get("model") or args.model,
            conversation_id=item.get("conversation_id") or args.conversation_id,
            mode=item.get("mode"),
            add_dir=list(item.get("add_dir") or []),
            patch=list(item.get("patch") or []),
            log_dir=item.get("log_dir") or args.log_dir,
            state_file=item.get("state_file"),
            output_file=item.get("output_file"),
            save_message_to=item.get("save_message_to"),
            progress=bool(getattr(args, "progress", False)),
            dry_run=bool(getattr(args, "dry_run", False)),
            timeout=item.get("timeout", args.timeout),
            max_chars=int(item.get("max_chars", args.max_chars)),
            raw_prompt=bool(item.get("raw_prompt", False)),
            env_file=args.env_file,
            policy_file=args.policy_file,
            telemetry_file=args.telemetry_file,
            providers_file=args.providers_file,
            pricing_file=args.pricing_file,
            task_name=task_name,
            role=role_name,
            session_id=item.get("session_id"),
        )
        task_namespaces.append(ns)

    policy = load_policy(policy_file=args.policy_file)
    pricing_cfg = load_pricing(pricing_file=args.pricing_file)
    today_summary = load_today_usage(args.telemetry_file, pricing_cfg=pricing_cfg)
    batch_block = evaluate_policy_guard(policy, today_summary)
    if batch_block is not None:
        _emit_result({"status": "error", **batch_block}, output_file)
        return 2

    if getattr(args, "dry_run", False):
        dry_results: list[dict[str, Any]] = []
        all_ready = True
        for ns in task_namespaces:
            rc_d, payload_d = _run_single_delegation(ns, defaults, is_resume=bool(ns.session_id), emit_output=False)
            payload_d.setdefault("task_name", ns.task_name)
            dry_results.append(payload_d)
            if rc_d != 0 or not payload_d.get("ready", payload_d.get("status") == "ok"):
                all_ready = False
        _emit_result(
            {
                "status": "ok" if all_ready else "warning",
                "dry_run": True,
                "ready": all_ready,
                "total": len(dry_results),
                "results": dry_results,
            },
            output_file,
        )
        return 0 if all_ready else 1

    started = time.monotonic()
    ordered_results: list[tuple[int, dict[str, Any]]] = [(-1, {})] * len(task_namespaces)
    workers = max(1, min(int(args.max_workers), len(task_namespaces)))

    batch_cancel_event = CancellationEvent()
    session_abort_event = threading.Event()
    abort_lock = threading.Lock()
    abort_info: dict[str, Any] = {}
    remaining_calls_budget = compute_remaining_quota(policy, today_summary)["remaining_calls"]
    live_cost_cny = float(today_summary.get("cost_cny") or 0.0)
    live_eff_tokens = int(today_summary.get("effective_tokens") or 0)

    prev_handlers: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        def _handle_batch_sig(_signum: int, _frame: Any) -> None:
            batch_cancel_event.set()

        for sig in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
            if sig is not None:
                try:
                    prev_handlers[sig] = signal.getsignal(sig)
                    signal.signal(sig, _handle_batch_sig)
                except (OSError, ValueError):
                    pass

    def _run_batch_item(ns: argparse.Namespace) -> tuple[int, dict[str, Any]]:
        nonlocal remaining_calls_budget, live_cost_cny, live_eff_tokens
        with abort_lock:
            if session_abort_event.is_set():
                code_str = str(abort_info.get("error_code") or "SESSION_BREAKER")
                skipped_payload: dict[str, Any] = {
                    "status": "skipped",
                    "error_code": "BATCH_ABORTED_BY_SESSION_BREAKER",
                    "recovery_scope": "session",
                    "task_name": ns.task_name,
                    "error_message": f"批处理因触发会话级熔断 ({code_str}) 而跳过本任务。",
                    "primary_agent_tip": abort_info.get("primary_agent_tip"),
                }
                if abort_info.get("limit_type"):
                    skipped_payload["limit_type"] = abort_info["limit_type"]
                return 2, skipped_payload
            live_block = evaluate_policy_guard(
                policy,
                {
                    **today_summary,
                    "cost_cny": live_cost_cny,
                    "effective_tokens": live_eff_tokens,
                    "calls": 0,
                },
            )
            if live_block is not None:
                abort_info.update(live_block)
                session_abort_event.set()
                return 2, {
                    "status": "skipped",
                    "task_name": ns.task_name,
                    **live_block,
                }
            if remaining_calls_budget is not None:
                if remaining_calls_budget <= 0:
                    cap = int(policy.get("daily_call_limit", 0))
                    err_msg = f"已达【每日调用次数上限】熔断：今日剩余可用次数已耗尽（上限 {cap} 次）。"
                    tip = build_primary_agent_tip("POLICY_DAILY_LIMIT_EXCEEDED", err_msg, limit_type="daily_call_limit")
                    abort_info.update(
                        {
                            "error_code": "POLICY_DAILY_LIMIT_EXCEEDED",
                            "limit_type": "daily_call_limit",
                            "error_message": err_msg,
                            "primary_agent_tip": tip,
                        }
                    )
                    session_abort_event.set()
                    return 2, {
                        "status": "skipped",
                        "error_code": "POLICY_DAILY_LIMIT_EXCEEDED",
                        "limit_type": "daily_call_limit",
                        "recovery_scope": "session",
                        "task_name": ns.task_name,
                        "error_message": err_msg,
                        "primary_agent_tip": tip,
                    }
                remaining_calls_budget -= 1

        rc_item, payload_item = _run_single_delegation(
            ns,
            defaults,
            is_resume=bool(ns.session_id),
            emit_output=False,
            cancel_event=batch_cancel_event,
        )
        with abort_lock:
            item_cost = float((payload_item.get("cost") or {}).get("total_cost_cny") or 0.0)
            item_usage = payload_item.get("usage") or {}
            item_eff = int(
                item_usage.get("effective_tokens")
                if item_usage.get("effective_tokens") is not None
                else (int(item_usage.get("input_tokens") or 0) + int(item_usage.get("output_tokens") or 0))
            )
            live_cost_cny = round(live_cost_cny + max(0.0, item_cost), 6)
            live_eff_tokens += max(0, item_eff)

            if not session_abort_event.is_set():
                if (
                    payload_item.get("status") != "ok"
                    and payload_item.get("recovery_scope") == "session"
                    and payload_item.get("error_code") != "POLICY_MODE_DENIED"
                ):
                    abort_info.update(
                        {
                            "error_code": payload_item.get("error_code"),
                            "limit_type": payload_item.get("limit_type"),
                            "error_message": payload_item.get("error_message"),
                            "primary_agent_tip": payload_item.get("primary_agent_tip"),
                        }
                    )
                    session_abort_event.set()
                else:
                    post_block = evaluate_policy_guard(
                        policy,
                        {
                            **today_summary,
                            "cost_cny": live_cost_cny,
                            "effective_tokens": live_eff_tokens,
                            "calls": 0,
                        },
                    )
                    if post_block is not None:
                        abort_info.update(post_block)
                        session_abort_event.set()
        return rc_item, payload_item

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {
                pool.submit(_run_batch_item, ns): i
                for i, ns in enumerate(task_namespaces)
            }
            for fut in concurrent.futures.as_completed(future_map):
                i = future_map[fut]
                try:
                    rc, payload = fut.result()
                except Exception as exc:  # noqa: BLE001
                    rc = 1
                    payload = {
                        "status": "error",
                        "error_code": "BATCH_TASK_EXCEPTION",
                        "error_message": str(exc),
                        "task_name": task_namespaces[i].task_name,
                    }
                payload.setdefault("task_name", task_namespaces[i].task_name)
                ordered_results[i] = (rc, payload)
    finally:
        for sig, handler in prev_handlers.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass

    agg_usage = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "effective_tokens": 0,
        "total_tokens": 0,
    }
    total_cny = 0.0
    total_usd = 0.0
    succeeded = 0
    failed = 0
    skipped = 0
    results_list: list[dict[str, Any]] = []

    for rc, payload in ordered_results:
        if rc == 0 and payload.get("status") == "ok":
            succeeded += 1
        elif payload.get("status") == "skipped":
            skipped += 1
        else:
            failed += 1
        u = payload.get("usage") or {}
        for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens"):
            agg_usage[k] += int(u.get(k) or 0)
        eff = int(u.get("effective_tokens") or (int(u.get("input_tokens") or 0) + int(u.get("output_tokens") or 0)))
        agg_usage["effective_tokens"] += eff
        cost = payload.get("cost") or {}
        total_cny += float(cost.get("total_cost_cny") or 0.0)
        total_usd += float(cost.get("total_cost_usd") or 0.0)
        results_list.append(payload)

    summary: dict[str, Any] = {
        "status": "ok" if (failed == 0 and skipped == 0) else ("partial" if succeeded > 0 else "error"),
        "total": len(results_list),
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,
        "aborted_early": session_abort_event.is_set(),
        "duration_sec": round(time.monotonic() - started, 2),
        "aggregate_usage": agg_usage,
        "aggregate_cost": {
            "total_cost_cny": round(total_cny, 6),
            "total_cost_usd": round(total_usd, 6),
        },
        "results": results_list,
    }
    if session_abort_event.is_set() and abort_info.get("primary_agent_tip"):
        summary["primary_agent_tip"] = abort_info["primary_agent_tip"]
    _emit_result(summary, output_file)
    return 0 if (failed == 0 and skipped == 0) else 1


def build_parser(defaults: dict[str, Any]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zero_g_offload",
        description="Universal subagent orchestration, pricing, and MCP monitoring CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doctor = sub.add_parser("doctor", help="Check active provider, API key, policy, and usage.")
    p_doctor.add_argument("--live", action="store_true", help="Run a live read-only check.")
    p_doctor.add_argument("--env-file", help="Custom .env file path.")
    p_doctor.add_argument("--policy-file", help="Custom policy.json file path.")
    p_doctor.add_argument("--telemetry-file", help="Custom telemetry JSONL file path.")
    p_doctor.add_argument("--providers-file", help="Custom providers.json file path.")
    p_doctor.add_argument("--pricing-file", help="Custom pricing.json file path.")

    sub.add_parser("roles", help="List available subagent roles.")

    p_providers = sub.add_parser("providers", help="List or manage configured API & CLI providers.")
    p_providers.add_argument("--env-file", help="Custom .env file path.")
    p_providers.add_argument("--providers-file", help="Custom providers.json file path.")
    p_providers.add_argument("--activate", help="Switch active_provider to this ID.")
    p_providers.add_argument("--set-fallback", help="Set fallback_provider ID (or 'none' to clear).")
    p_providers.add_argument(
        "--bind-role",
        action="append",
        default=[],
        help="Bind a role to a provider: role=provider_id or role=none (repeatable).",
    )

    p_policy = sub.add_parser("policy", help="Inspect or update delegation policy & circuit breakers.")
    p_policy.add_argument("--policy-file", help="Custom policy.json file path.")
    p_policy.add_argument("--preset", choices=["conservative", "balanced", "aggressive"], help="Apply an intensity preset.")
    pol_en = p_policy.add_mutually_exclusive_group()
    pol_en.add_argument("--enable", action="store_true", help="Enable subagent delegation.")
    pol_en.add_argument("--disable", action="store_true", help="Disable subagent delegation.")
    p_policy.add_argument("--delegation-mode", choices=["auto", "threshold"], help="Delegation mode.")
    p_policy.add_argument(
        "--permission-mode",
        choices=["follow-primary", "read-only", "workspace-write", "danger-full-access"],
        help="Sandbox permission profile.",
    )
    p_policy.add_argument("--limit-mode", choices=["cost", "tokens"], help="Active daily quota mode.")
    p_policy.add_argument("--daily-cost", type=float, help="Daily cost cap in CNY (0=unlimited).")
    p_policy.add_argument("--daily-tokens", type=int, help="Daily effective token cap (0=unlimited).")
    p_policy.add_argument("--daily-calls", type=int, help="Daily call cap (0=unlimited).")
    p_policy.add_argument("--max-turns", type=int, help="Max resume turns per task.")

    p_pricing = sub.add_parser("pricing", help="Show, sync, or override model token pricing table.")
    p_pricing.add_argument("--pricing-file", help="Custom pricing.json file path.")
    p_pricing.add_argument("--sync", action="store_true", help="Fetch live USD/CNY rate and online model prices.")
    p_pricing.add_argument("--set-model", help="Create or update pricing for a specific model key.")
    p_pricing.add_argument("--input-price", type=float, help="Input price per 1M tokens.")
    p_pricing.add_argument("--cache-read-price", type=float, help="Cache read price per 1M tokens.")
    p_pricing.add_argument("--cache-write-price", type=float, help="Cache write price per 1M tokens.")
    p_pricing.add_argument("--output-price", type=float, help="Output price per 1M tokens.")
    p_pricing.add_argument("--currency", choices=["USD", "CNY"], help="Pricing currency for --set-model.")

    p_usage = sub.add_parser("usage", help="Summarize token usage and costs across 5 dimensions.")
    p_usage.add_argument("--telemetry-file", help="Custom telemetry JSONL file path.")
    p_usage.add_argument("--pricing-file", help="Custom pricing.json file path.")

    p_export = sub.add_parser("export-mcp-config", help="Export local MCP or ACP client settings.")
    p_export.add_argument(
        "--host",
        choices=["all", "antigravity", "mcp", "claude-code", "codex", "acp", "zed", "jetbrains", "harness-workbuddy"],
        default="all",
        help="Target host agent.",
    )
    p_export.add_argument(
        "--config-only", action="store_true",
        help="Print only one client's JSON configuration or Codex TOML, without the response wrapper.",
    )

    p_tasks = sub.add_parser("tasks", help="List tracked task sessions under --workdir.")
    p_tasks.add_argument("--workdir", default=".", help="Working directory to inspect.")
    p_tasks.add_argument("--log-dir", help="Log directory used when invoking read-only tasks.")
    p_tasks.add_argument("--state-file", help="Explicit state JSON path to inspect.")

    p_run = sub.add_parser("run", help="Start a new subagent task.")
    _add_common_exec_args(p_run, defaults)
    p_run.add_argument("--task-name", help="Logical task name to bind session_id for easy resume.")
    p_run.add_argument("--role", default=defaults.get("default_role", "coder"), help="Role from roles.json.")
    p_run.add_argument("--session-id", help=argparse.SUPPRESS)

    p_resume = sub.add_parser("resume", help="Resume an existing subagent session.")
    _add_common_exec_args(p_resume, defaults)
    target_group = p_resume.add_mutually_exclusive_group(required=True)
    target_group.add_argument("--task-name", help="Registered task name in .zero-g-state.json.")
    target_group.add_argument("--session-id", help="Explicit session ID.")

    p_batch = sub.add_parser("batch", help="Execute multiple independent subagent tasks in parallel.")
    p_batch.add_argument("--spec", required=True, help="Path to JSON batch specification file.")
    p_batch.add_argument("--max-workers", type=int, default=3, help="Max concurrent subagents (default: 3).")
    p_batch.add_argument(
        "--allow-shared-workdir",
        action="store_true",
        help="Allow concurrent writable tasks targeting the same workdir.",
    )
    p_batch.add_argument(
        "--progress",
        action="store_true",
        help="Emit compact per-step progress heartbeats to stderr while running.",
    )
    p_batch.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate policy, quota, modes, and provider health for all batch tasks without executing.",
    )
    p_batch.add_argument("--provider", help="Default provider ID from config/providers.json.")
    p_batch.add_argument("--fallback-provider", help="Default fallback provider ID for non-resume failover.")
    p_batch.add_argument("--model", help="Default model override.")
    p_batch.add_argument("--conversation-id", help="Default conversation ID for usage records.")
    p_batch.add_argument("--log-dir", help="Default log directory.")
    p_batch.add_argument("--output-file", help="Write aggregated JSON summary to this UTF-8 file.")
    p_batch.add_argument("--timeout", type=int, default=None, help="Per-task timeout override in seconds.")
    p_batch.add_argument("--max-chars", type=int, default=int(defaults.get("max_chars", 2500)), help="Max characters for summary.")
    p_batch.add_argument("--env-file", help="Custom .env file path.")
    p_batch.add_argument("--policy-file", help="Custom policy.json file path.")
    p_batch.add_argument("--telemetry-file", help="Custom telemetry JSONL file path.")
    p_batch.add_argument("--providers-file", help="Custom providers.json file path.")
    p_batch.add_argument("--pricing-file", help="Custom pricing.json file path.")

    p_import = sub.add_parser("import-logs", help="Import historical *.jsonl logs into usage telemetry.")
    p_import.add_argument("--logs-dir", required=True, help="Directory containing *.jsonl logs.")
    p_import.add_argument("--telemetry-file", help="Custom telemetry JSONL file path.")

    p_gc = sub.add_parser("gc", help="Prune aged JSONL logs, session transcripts, and stale state entries (never touches usage_history.jsonl).")
    p_gc.add_argument("--workdir", default=".", help="Working directory whose .zero-g-logs and state file to inspect.")
    p_gc.add_argument("--state-file", help="Explicit state JSON path to prune.")
    p_gc.add_argument("--max-age-days", type=float, default=30, help="Delete logs/sessions/tasks older than N days (default: 30).")
    p_gc.add_argument("--dry-run", action="store_true", help="Report what would be deleted without modifying files.")

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0].startswith("-") and raw_args[0] not in ("-h", "--help"):
        subcmd = "resume" if "--session-id" in raw_args else "run"
        raw_args = [subcmd, *raw_args]

    defaults = load_defaults()
    parser = build_parser(defaults)
    args = parser.parse_args(raw_args)

    if args.command == "doctor":
        return cmd_doctor(args, defaults)
    if args.command == "roles":
        return cmd_roles(args)
    if args.command == "providers":
        return cmd_providers(args)
    if args.command == "policy":
        return cmd_policy(args)
    if args.command == "pricing":
        return cmd_pricing(args)
    if args.command == "usage":
        return cmd_usage(args)
    if args.command == "export-mcp-config":
        return cmd_export_mcp_config(args)
    if args.command == "tasks":
        return cmd_tasks(args, defaults)
    if args.command == "run":
        return _execute_delegation(args, defaults, is_resume=False)
    if args.command == "resume":
        return _execute_delegation(args, defaults, is_resume=True)
    if args.command == "batch":
        return cmd_batch(args, defaults)
    if args.command == "import-logs":
        return cmd_import_logs(args)
    if args.command == "gc":
        return cmd_gc(args, defaults)
    return 2
