"""External CLI agent adapters (Claude Code, Codex CLI, and generic WorkBuddy/custom CLIs)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ..runner import run_process_with_idle_timeout, truncate_text
from .base import ExecutionRequest, ExecutionResult, SubagentAdapter, TokenUsage, build_primary_agent_tip


def _write_cli_log(
    log_dir: Path,
    prefix: str,
    meta: dict[str, Any],
    raw_stdout: str,
    raw_stderr: str,
) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    log_path = log_dir / f"{prefix}_{stamp}_{os.getpid()}.jsonl"
    lines = [json.dumps({"type": "delegate_meta", **meta}, ensure_ascii=False)]
    if raw_stdout.strip():
        lines.extend(raw_stdout.splitlines())
    if raw_stderr.strip():
        lines.append(json.dumps({"type": "delegate_stderr", "text": raw_stderr}, ensure_ascii=False))
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log_path


def _extract_cli_usage_and_text(raw_stdout: str) -> tuple[str, TokenUsage, str | None, int]:
    """Best-effort parser supporting JSON single-object, NDJSON events, or plain text."""
    usage = TokenUsage()
    session_id: str | None = None
    final_text = ""
    steps = 1

    stripped = raw_stdout.strip()
    if not stripped:
        return "", usage, None, 0

    parsed_objs: list[dict[str, Any]] = []
    try:
        whole = json.loads(stripped)
        if isinstance(whole, dict):
            parsed_objs.append(whole)
    except json.JSONDecodeError:
        for line in stripped.splitlines():
            try:
                obj = json.loads(line.strip())
                if isinstance(obj, dict):
                    parsed_objs.append(obj)
            except json.JSONDecodeError:
                continue

    if not parsed_objs:
        return stripped, usage, None, 1

    for obj in parsed_objs:
        sid = obj.get("session_id") or obj.get("sessionId")
        if isinstance(sid, str) and sid:
            session_id = sid

        for key in ("result", "text", "content", "final_message", "message"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                final_text = val

        raw_usage = obj.get("usage")
        if isinstance(raw_usage, dict):
            in_tok = int(raw_usage.get("input_tokens") or raw_usage.get("inputTokens") or raw_usage.get("prompt_tokens") or 0)
            out_tok = int(raw_usage.get("output_tokens") or raw_usage.get("outputTokens") or raw_usage.get("completion_tokens") or 0)
            cr_tok = int(raw_usage.get("cache_read_input_tokens") or raw_usage.get("cache_read_tokens") or raw_usage.get("cacheReadTokens") or 0)
            cw_tok = int(raw_usage.get("cache_creation_input_tokens") or raw_usage.get("cache_write_tokens") or 0)
            tot_tok = int(raw_usage.get("total_tokens") or raw_usage.get("totalTokens") or (in_tok + out_tok + cr_tok + cw_tok))
            usage = TokenUsage(
                input_tokens=max(0, in_tok),
                output_tokens=max(0, out_tok),
                cache_read_tokens=max(0, cr_tok),
                cache_write_tokens=max(0, cw_tok),
                total_tokens=max(0, tot_tok),
            )

    steps = max(1, len(parsed_objs))
    if not final_text:
        final_text = stripped
    return final_text, usage, session_id, steps


class _BaseCliAdapter(SubagentAdapter):
    default_command: str = ""

    def _resolve_command(self, provider_cfg: dict[str, Any], env: dict[str, str]) -> str | None:
        cmd = str(provider_cfg.get("command") or self.default_command).strip()
        if not cmd:
            return None
        p = Path(cmd)
        if p.is_file():
            return str(p)
        return shutil.which(cmd, path=env.get("PATH"))

    def _build_args(
        self,
        cmd_bin: str,
        request: ExecutionRequest,
        provider_cfg: dict[str, Any],
    ) -> list[str]:
        template = provider_cfg.get("args_template") or []
        if isinstance(template, list) and template:
            mapping = {
                "workdir": str(request.workdir),
                "mode": request.mode,
                "model": str(request.model_override or provider_cfg.get("model") or ""),
                "session_id": str(request.session_id or ""),
            }
            return [cmd_bin, *[str(item).format(**mapping) for item in template]]
        return [cmd_bin]

    def execute(
        self,
        request: ExecutionRequest,
        provider_cfg: dict[str, Any],
        env: dict[str, str],
    ) -> ExecutionResult:
        cmd_bin = self._resolve_command(provider_cfg, env)
        if not cmd_bin:
            cmd_name = str(provider_cfg.get("command") or self.default_command or "<unset>")
            err_msg = f"未找到外部 Agent CLI 命令: {cmd_name}"
            return ExecutionResult(
                status="error",
                exit_code=2,
                error_code="CLI_NOT_FOUND",
                error_message=err_msg,
                primary_agent_tip=build_primary_agent_tip("CLI_NOT_FOUND", err_msg),
            )

        cmd = self._build_args(cmd_bin, request, provider_cfg)
        started = time.monotonic()
        timeout_reason: str | None = None
        exit_code = 1
        raw_stdout = ""
        raw_stderr = ""

        try:
            exit_code, raw_stdout, raw_stderr, timeout_reason = run_process_with_idle_timeout(
                cmd,
                input_bytes=request.prompt.encode("utf-8"),
                cwd=request.workdir,
                env=env,
                timeout_sec=request.timeout,
                idle_timeout_sec=request.idle_timeout,
            )
        except OSError as exc:
            raw_stderr = str(exc)

        timed_out = timeout_reason is not None
        duration_sec = round(time.monotonic() - started, 2)
        final_text, usage, parsed_sid, steps = _extract_cli_usage_and_text(raw_stdout)
        log_dir = request.log_dir or (request.workdir / ".zero-g-logs")
        log_file = _write_cli_log(
            log_dir,
            self.adapter_type,
            {
                "adapter": self.adapter_type,
                "cmd": cmd,
                "workdir": str(request.workdir),
                "exit_code": exit_code,
                "timed_out": timed_out,
                "timeout_reason": timeout_reason,
                "duration_sec": duration_sec,
            },
            raw_stdout,
            raw_stderr,
        )

        stderr_tail = None
        if raw_stderr.strip():
            stderr_tail = "\n".join(raw_stderr.strip().splitlines()[-5:])

        limit_type: str | None = None
        error_code: str | None = None
        error_message: str | None = None
        if timeout_reason == "idle":
            status = "timeout"
            error_code = "SUBAGENT_IDLE_TIMEOUT"
            limit_type = "idle_timeout_sec"
            error_message = f"外部 CLI 连续 {request.idle_timeout}s 未生成输出（空闲超时熔断）"
        elif timeout_reason == "total":
            status = "timeout"
            error_code = "SUBAGENT_TIMEOUT"
            limit_type = "max_call_duration_sec"
            error_message = f"CLI 执行超过单次时长上限（>{request.timeout}s）"
        elif exit_code == 0:
            status = "ok"
        else:
            status = "error"
            error_code = "CLI_ERROR"
            error_message = stderr_tail or f"CLI 异常退出（exit_code={exit_code}）"

        return ExecutionResult(
            status=status,
            exit_code=exit_code,
            session_id=parsed_sid or request.session_id,
            duration_sec=duration_sec,
            steps=steps,
            usage=usage,
            final_message=truncate_text(final_text, request.max_chars, log_file),
            full_final_message=final_text,
            log_file=str(log_file),
            error_code=error_code,
            error_message=error_message,
            stderr_tail=stderr_tail if status != "ok" else None,
            limit_type=limit_type,
            primary_agent_tip=(
                build_primary_agent_tip(error_code or "CLI_ERROR", error_message or "", limit_type=limit_type)
                if status != "ok"
                else None
            ),
        )

    def check_health(
        self,
        provider_cfg: dict[str, Any],
        env: dict[str, str],
    ) -> dict[str, Any]:
        resolved = self._resolve_command(provider_cfg, env)
        key_env = str(provider_cfg.get("api_key_env") or "").strip()
        has_key = bool(env.get(key_env, "").strip()) if key_env else True
        return {
            "ready": bool(resolved and has_key),
            "binary": resolved,
            "api_key_env": key_env,
            "api_key_configured": has_key,
        }


class ClaudeCodeAdapter(_BaseCliAdapter):
    adapter_type = "claude_code"
    display_name = "Claude Code CLI"
    default_command = "claude"

    def _build_args(
        self,
        cmd_bin: str,
        request: ExecutionRequest,
        provider_cfg: dict[str, Any],
    ) -> list[str]:
        if provider_cfg.get("args_template"):
            return super()._build_args(cmd_bin, request, provider_cfg)
        args = [cmd_bin, "-p", "--output-format", "json"]
        if request.session_id:
            args.extend(["--resume", request.session_id])
        return args


class CodexCliAdapter(_BaseCliAdapter):
    adapter_type = "codex_cli"
    display_name = "OpenAI Codex CLI"
    default_command = "codex"

    def _build_args(
        self,
        cmd_bin: str,
        request: ExecutionRequest,
        provider_cfg: dict[str, Any],
    ) -> list[str]:
        if provider_cfg.get("args_template"):
            return super()._build_args(cmd_bin, request, provider_cfg)
        return [cmd_bin, "exec", "--json", "-"]


class GenericCliAdapter(_BaseCliAdapter):
    adapter_type = "generic_cli"
    display_name = "通用外部 Agent CLI (WorkBuddy 等)"
    default_command = ""
