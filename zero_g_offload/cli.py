"""Unified CLI for the universal subagent orchestration, pricing, and MCP plugin."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import signal
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from .adapters import ExecutionRequest, build_primary_agent_tip, get_adapter, get_recovery_scope
from .config import (
    FRAMEWORK_ROOT,
    load_defaults,
    load_env_vars,
    load_policy,
    load_roles,
    resolve_dsh_binary,
)
from .debug_log import debug_log
from .pricing import calculate_cost, load_pricing, sync_online_pricing
from .prompts import build_prompt
from .providers import (
    build_mcp_client_configs,
    get_provider,
    list_providers_with_status,
)
from .state import TaskStateStore
from .telemetry import (
    append_usage_record,
    detect_conversation_meta,
    load_usage_records,
    summarize_usage,
)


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
    return FRAMEWORK_ROOT / "data" / "readonly_states" / f"{digest}_{defaults.get('state_file_name', '.zero-g-state.json').lstrip('.')}"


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
        log_dir = FRAMEWORK_ROOT / "data" / "readonly_logs"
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
) -> tuple[dict[str, Any], int]:
    """Assemble environment, active provider, key, policy, and today's cost status."""
    cfg_defaults = defaults or load_defaults()
    env, api_key_source, env_path = load_env_vars(env_file)
    policy = load_policy(policy_file=policy_file)
    policy_enabled = bool(policy.get("enabled", True))
    dsh_bin = resolve_dsh_binary(env)

    active_pid, active_cfg = get_provider(providers_file=providers_file)
    adapter_type = str(active_cfg.get("adapter") or "dsh")
    adapter = get_adapter(adapter_type)
    provider_health = adapter.check_health(active_cfg, env)

    key_env = str(active_cfg.get("api_key_env") or "DEEPSEEK_API_KEY").strip()
    active_key_configured = bool(env.get(key_env, "").strip()) if key_env else True
    api_configured = active_key_configured or (api_key_source != "missing")

    pricing_cfg = load_pricing(pricing_file=pricing_file)
    usage_summary = summarize_usage(
        load_usage_records(telemetry_file),
        pricing_cfg=pricing_cfg,
    )
    today_usage = usage_summary["today"]

    daily_token_limit = int(policy.get("daily_token_limit", 0))
    daily_call_limit = int(policy.get("daily_call_limit", 0))
    daily_cost_limit = float(policy.get("daily_cost_limit_cny", 0.0))
    daily_blocked = (
        (daily_token_limit > 0 and today_usage["total_tokens"] >= daily_token_limit)
        or (daily_call_limit > 0 and today_usage["calls"] >= daily_call_limit)
        or (daily_cost_limit > 0 and today_usage["cost_cny"] >= daily_cost_limit)
    )

    ready = bool(provider_health.get("ready") and policy_enabled and not daily_blocked)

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
            "source": "env/.env" if active_key_configured else api_key_source,
        },
        "policy": policy,
        "today_usage": today_usage,
    }

    if not policy_enabled:
        report["next_step"] = "策略已禁用子代理调用（policy.json 中 enabled=false），请在面板或配置中启用。"
    elif daily_blocked:
        report["next_step"] = "今日调用次数、Token 或费用已达到每日熔断上限，可在面板调整上限后继续。"
    elif not provider_health.get("ready"):
        report["next_step"] = (
            f"当前激活供应商 '{active_pid}' 未就绪：请检查 {env_path} 中 {key_env or '密钥'} 或二进制命令。"
        )

    if live:
        if not policy_enabled:
            report["live_check"] = {
                "status": "error",
                "error_code": "POLICY_DISABLED",
                "error_message": "策略已禁用子代理调用",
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
                timeout=60,
                max_chars=200,
                env_file_path=env_path,
                task_name="doctor-live",
                role="researcher",
            )
            live_res = adapter.execute(req, active_cfg, env)
            report["live_check"] = {
                "status": live_res.status,
                "session_id": live_res.session_id,
                "final_message": live_res.final_message,
                "usage": live_res.usage.to_dict(),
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
    env, _source, _env_path = load_env_vars(args.env_file)
    active_pid, items = list_providers_with_status(
        env,
        providers_file=args.providers_file,
    )
    _emit_json({"status": "ok", "active_provider": active_pid, "providers": items})
    return 0


def cmd_pricing(args: argparse.Namespace) -> int:
    if getattr(args, "sync", False):
        cfg = sync_online_pricing(pricing_file=args.pricing_file)
    else:
        cfg = load_pricing(pricing_file=args.pricing_file)
    _emit_json({"status": "ok", **cfg})
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    pricing_cfg = load_pricing(pricing_file=args.pricing_file)
    records = load_usage_records(args.telemetry_file)
    summary = summarize_usage(records, pricing_cfg=pricing_cfg)
    _emit_json({"status": "ok", **summary})
    return 0


def cmd_export_mcp_config(args: argparse.Namespace) -> int:
    configs = build_mcp_client_configs()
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


def _execute_delegation(
    args: argparse.Namespace,
    defaults: dict[str, Any],
    *,
    is_resume: bool,
) -> int:
    output_file: str | None = getattr(args, "output_file", None)
    workdir = Path(args.workdir).resolve()
    if not workdir.is_dir():
        _emit_result(
            {
                "status": "error",
                "error_code": "INVALID_WORKDIR",
                "error_message": f"工作目录不存在: {workdir}",
            },
            output_file,
        )
        return 2

    task_text, task_err = _read_task_text(args.task, args.task_file)
    if task_err or task_text is None:
        _emit_result(
            {
                "status": "error",
                "error_code": "INVALID_TASK",
                "error_message": task_err or "任务无效",
            },
            output_file,
        )
        return 2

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
                _emit_result(
                    {
                        "status": "error",
                        "error_code": "TASK_NOT_FOUND",
                        "error_message": f"未在 {[str(p) for p in candidates]} 找到任务 '{task_name}' 的 session_id",
                    },
                    output_file,
                )
                return 2
            session_id = str(saved_entry["session_id"])
            role_name = role_arg or str(saved_entry.get("role") or role_name)
    elif getattr(args, "session_id", None):
        session_id = args.session_id
        is_resume = True

    if role_name not in roles:
        _emit_result(
            {
                "status": "error",
                "error_code": "UNKNOWN_ROLE",
                "error_message": f"未知角色 '{role_name}'，可用角色: {', '.join(roles.keys())}",
            },
            output_file,
        )
        return 2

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
    if not policy.get("enabled", True):
        err_msg = "策略已禁用子代理调用（policy.enabled=false，触发【插件总开关关闭】）。"
        debug_log("cli", "policy_blocked", {"code": "POLICY_DISABLED", "limit_type": "enabled", "role": role_name, "mode": mode})
        _emit_result(
            {
                "status": "error",
                "error_code": "POLICY_DISABLED",
                "limit_type": "enabled",
                "recovery_scope": get_recovery_scope("POLICY_DISABLED", "enabled"),
                "error_message": err_msg,
                "primary_agent_tip": build_primary_agent_tip("POLICY_DISABLED", err_msg, limit_type="enabled"),
            },
            output_file,
        )
        return 2

    allowed_modes = policy.get("allowed_modes", ["read-only", "workspace-write", "danger-full-access"])
    if mode not in allowed_modes:
        err_msg = f"权限模式 '{mode}' 不在策略允许列表 {allowed_modes} 内（触发【沙箱权限模式限制】）。"
        debug_log("cli", "policy_blocked", {"code": "POLICY_MODE_DENIED", "limit_type": "allowed_modes", "mode": mode})
        _emit_result(
            {
                "status": "error",
                "error_code": "POLICY_MODE_DENIED",
                "limit_type": "allowed_modes",
                "recovery_scope": get_recovery_scope("POLICY_MODE_DENIED", "allowed_modes"),
                "error_message": err_msg,
                "primary_agent_tip": build_primary_agent_tip("POLICY_MODE_DENIED", err_msg, limit_type="allowed_modes"),
            },
            output_file,
        )
        return 2

    if task_name:
        saved_state = store.get(task_name)
        max_turns = int(policy.get("max_turns_per_task", 12))
        if saved_state and int(saved_state.get("turns", 0)) >= max_turns:
            err_msg = (
                f"任务 '{task_name}' 已达【单任务最大续接轮次上限】"
                f" ({int(saved_state.get('turns', 0))}/{max_turns})，已触发熔断。"
            )
            _emit_result(
                {
                    "status": "error",
                    "error_code": "POLICY_MAX_TURNS_EXCEEDED",
                    "limit_type": "max_turns_per_task",
                    "recovery_scope": get_recovery_scope("POLICY_MAX_TURNS_EXCEEDED", "max_turns_per_task"),
                    "error_message": err_msg,
                    "primary_agent_tip": build_primary_agent_tip("POLICY_MAX_TURNS_EXCEEDED", err_msg, limit_type="max_turns_per_task"),
                    "task_name": task_name,
                    "turns": int(saved_state.get("turns", 0)),
                },
                output_file,
            )
            return 2

    pricing_cfg = load_pricing(pricing_file=args.pricing_file)
    today_summary = summarize_usage(
        load_usage_records(args.telemetry_file),
        pricing_cfg=pricing_cfg,
    )["today"]

    limit_mode = str(policy.get("daily_limit_mode") or "cost").strip().lower()
    daily_token_limit = int(policy.get("daily_token_limit", 0))
    daily_call_limit = int(policy.get("daily_call_limit", 0))
    daily_cost_limit = float(policy.get("daily_cost_limit_cny", 0.0))
    eff_tokens = int(today_summary.get("effective_tokens") or (today_summary["input_tokens"] + today_summary["output_tokens"]))

    if limit_mode == "tokens" and daily_token_limit > 0 and eff_tokens >= daily_token_limit:
        err_msg = (
            f"已达【每日有效 Token 上限】熔断：今日有效消耗 {eff_tokens:,} tokens "
            f"(input+output，不含缓存) >= 上限 {daily_token_limit:,} tokens。"
        )
        _emit_result(
            {
                "status": "error",
                "error_code": "POLICY_DAILY_LIMIT_EXCEEDED",
                "limit_type": "daily_token_limit",
                "recovery_scope": "session",
                "error_message": err_msg,
                "primary_agent_tip": build_primary_agent_tip("POLICY_DAILY_LIMIT_EXCEEDED", err_msg, limit_type="daily_token_limit"),
            },
            output_file,
        )
        return 2
    if daily_call_limit > 0 and today_summary["calls"] >= daily_call_limit:
        err_msg = (
            f"已达【每日调用次数上限】熔断：今日已调用 {today_summary['calls']} 次 "
            f">= 上限 {daily_call_limit} 次。"
        )
        _emit_result(
            {
                "status": "error",
                "error_code": "POLICY_DAILY_LIMIT_EXCEEDED",
                "limit_type": "daily_call_limit",
                "recovery_scope": "session",
                "error_message": err_msg,
                "primary_agent_tip": build_primary_agent_tip("POLICY_DAILY_LIMIT_EXCEEDED", err_msg, limit_type="daily_call_limit"),
            },
            output_file,
        )
        return 2
    if limit_mode == "cost" and daily_cost_limit > 0 and today_summary["cost_cny"] >= daily_cost_limit:
        err_msg = (
            f"已达【每日费用上限 (CNY)】熔断：今日预估费用 ¥{today_summary['cost_cny']:.2f} "
            f">= 上限 ¥{daily_cost_limit:.2f}。"
        )
        _emit_result(
            {
                "status": "error",
                "error_code": "POLICY_DAILY_LIMIT_EXCEEDED",
                "limit_type": "daily_cost_limit_cny",
                "recovery_scope": "session",
                "error_message": err_msg,
                "primary_agent_tip": build_primary_agent_tip("POLICY_DAILY_LIMIT_EXCEEDED", err_msg, limit_type="daily_cost_limit_cny"),
            },
            output_file,
        )
        return 2

    try:
        provider_id, provider_cfg = get_provider(
            args.provider,
            providers_file=args.providers_file,
        )
        adapter = get_adapter(str(provider_cfg.get("adapter") or "dsh"))
    except ValueError as exc:
        debug_log("cli", "invalid_provider", {"provider": args.provider, "error": str(exc)})
        _emit_result(
            {
                "status": "error",
                "error_code": "INVALID_PROVIDER",
                "recovery_scope": "session",
                "error_message": str(exc),
                "primary_agent_tip": build_primary_agent_tip("INVALID_PROVIDER", str(exc)),
            },
            output_file,
        )
        return 2

    model_name = str(args.model or provider_cfg.get("model") or "deepseek-flash")
    policy_max_dur = int(policy.get("max_call_duration_sec", 600))
    call_timeout = int(args.timeout) if args.timeout is not None else (policy_max_dur if policy_max_dur > 0 else int(defaults.get("timeout_sec", 600)))
    if policy_max_dur > 0 and (call_timeout <= 0 or call_timeout > policy_max_dur):
        call_timeout = policy_max_dur
    idle_timeout = int(policy.get("idle_timeout_sec", 180))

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
    prompt = build_prompt(
        task_text,
        role_cfg=role_cfg,
        is_resume=is_resume,
        raw_prompt=args.raw_prompt,
    )

    env, _source, env_path = load_env_vars(args.env_file)

    cancel_event = threading.Event()
    prev_handlers: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        def _handle_sig(_signum: int, _frame: Any) -> None:
            cancel_event.set()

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
        cancel_event=cancel_event,
    )
    try:
        exec_result = adapter.execute(req, provider_cfg, env)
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
    cost_info = calculate_cost(result["usage"], model=model_name, pricing_cfg=pricing_cfg)
    result["provider_id"] = provider_id
    result["model"] = model_name
    result["role"] = role_name
    result["mode"] = mode
    result["cost"] = cost_info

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
        append_usage_record(
            {
                "conversation_id": conv_id,
                "conversation_label": conv_label,
                "provider_id": provider_id,
                "model": model_name,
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
            },
            telemetry_file=args.telemetry_file,
        )

    _emit_result(result, output_file)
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
    return 0 if result["status"] == "ok" else 1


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

    p_providers = sub.add_parser("providers", help="List configured API & CLI providers.")
    p_providers.add_argument("--env-file", help="Custom .env file path.")
    p_providers.add_argument("--providers-file", help="Custom providers.json file path.")

    p_pricing = sub.add_parser("pricing", help="Show or sync model token pricing table.")
    p_pricing.add_argument("--pricing-file", help="Custom pricing.json file path.")
    p_pricing.add_argument("--sync", action="store_true", help="Fetch live USD/CNY rate and online model prices.")

    p_usage = sub.add_parser("usage", help="Summarize token usage and costs across 5 dimensions.")
    p_usage.add_argument("--telemetry-file", help="Custom telemetry JSONL file path.")
    p_usage.add_argument("--pricing-file", help="Custom pricing.json file path.")

    p_export = sub.add_parser("export-mcp-config", help="Export MCP server config for external host agents.")
    p_export.add_argument(
        "--host",
        choices=["all", "antigravity", "claude-code", "codex", "harness-workbuddy"],
        default="all",
        help="Target host agent.",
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
    return 2
