"""DeepSeek Harness (dsh headless) adapter implementing SubagentAdapter."""

from __future__ import annotations

from typing import Any

from ..config import resolve_dsh_for_health
from ..runner import run_dsh_task
from .base import ExecutionRequest, ExecutionResult, SubagentAdapter, TokenUsage


class DshAdapter(SubagentAdapter):
    """Adapter wrapping `dsh --profile headless`."""

    adapter_type = "dsh"
    display_name = "DeepSeek Harness (dsh)"

    def execute(
        self,
        request: ExecutionRequest,
        provider_cfg: dict[str, Any],
        env: dict[str, str],
    ) -> ExecutionResult:
        res = run_dsh_task(
            workdir=request.workdir,
            prompt=request.prompt,
            env=env,
            profile=str(provider_cfg.get("profile") or "headless"),
            mode=request.mode,
            add_dirs=request.add_dirs,
            patch_paths=request.patch_paths,
            session_id=request.session_id,
            log_dir=request.log_dir,
            timeout=request.timeout,
            idle_timeout=request.idle_timeout,
            max_chars=request.max_chars,
            env_file_path=request.env_file_path,
            api_key_env=str(provider_cfg.get("api_key_env") or "DEEPSEEK_API_KEY"),
            task_name=request.task_name,
            role=request.role,
            on_session_id=request.on_session_id,
            on_progress=request.on_progress,
            cancel_event=request.cancel_event,
        )
        raw_usage = res.get("usage") or {}
        usage = TokenUsage(
            input_tokens=int(raw_usage.get("input_tokens") or 0),
            output_tokens=int(raw_usage.get("output_tokens") or 0),
            cache_read_tokens=int(raw_usage.get("cache_read_tokens") or 0),
            cache_write_tokens=int(raw_usage.get("cache_write_tokens") or 0),
            total_tokens=int(raw_usage.get("total_tokens") or 0),
        )
        return ExecutionResult(
            status=res["status"],
            exit_code=int(res["exit_code"]),
            session_id=res.get("session_id"),
            duration_sec=float(res.get("duration_sec") or 0.0),
            steps=int(res.get("steps") or 0),
            usage=usage,
            final_message=str(res.get("final_message") or ""),
            full_final_message=str(res.get("full_final_message") or res.get("final_message") or ""),
            log_file=str(res.get("log_file") or ""),
            error_code=res.get("error_code"),
            error_message=res.get("error_message"),
            stderr_tail=res.get("stderr_tail"),
            limit_type=res.get("limit_type"),
            recovery_scope=res.get("recovery_scope"),
            primary_agent_tip=res.get("primary_agent_tip"),
        )

    def check_health(
        self,
        provider_cfg: dict[str, Any],
        env: dict[str, str],
    ) -> dict[str, Any]:
        dsh_bin = resolve_dsh_for_health(env)
        key_env = str(provider_cfg.get("api_key_env") or "DEEPSEEK_API_KEY").strip()
        has_key = bool(env.get(key_env, "").strip()) if key_env else True
        return {
            "ready": bool(dsh_bin and has_key),
            "binary": dsh_bin,
            "api_key_env": key_env,
            "api_key_configured": has_key,
        }
