"""Standard OpenAI-compatible HTTP API adapter using Python stdlib urllib."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from ..runner import truncate_text
from .base import ExecutionRequest, ExecutionResult, SubagentAdapter, TokenUsage, build_primary_agent_tip


def _extract_openai_usage(raw_usage: Any) -> TokenUsage:
    if not isinstance(raw_usage, dict):
        return TokenUsage()
    input_tokens = int(raw_usage.get("prompt_tokens") or raw_usage.get("input_tokens") or 0)
    output_tokens = int(raw_usage.get("completion_tokens") or raw_usage.get("output_tokens") or 0)
    details = raw_usage.get("prompt_tokens_details")
    cached = 0
    if isinstance(details, dict):
        cached = int(details.get("cached_tokens") or 0)
    if not cached:
        cached = int(raw_usage.get("prompt_cache_hit_tokens") or 0)
    total_tokens = int(raw_usage.get("total_tokens") or (input_tokens + output_tokens))
    return TokenUsage(
        input_tokens=max(0, input_tokens),
        output_tokens=max(0, output_tokens),
        cache_read_tokens=max(0, cached),
        cache_write_tokens=0,
        total_tokens=max(0, total_tokens),
    )


class OpenAICompatAdapter(SubagentAdapter):
    """Adapter for any OpenAI-compatible /chat/completions endpoint."""

    adapter_type = "openai_compat"
    display_name = "OpenAI 兼容 HTTP API"

    def execute(
        self,
        request: ExecutionRequest,
        provider_cfg: dict[str, Any],
        env: dict[str, str],
    ) -> ExecutionResult:
        base_url = str(provider_cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
        model = str(request.model_override or provider_cfg.get("model") or "gpt-4o-mini")
        key_env = str(provider_cfg.get("api_key_env") or "").strip()
        api_key = env.get(key_env, "").strip() if key_env else ""

        is_local = any(h in base_url.lower() for h in ("localhost", "127.0.0.1", "0.0.0.0"))
        if key_env and not api_key and not is_local:
            return ExecutionResult(
                status="error",
                exit_code=1,
                error_code="MISSING_CREDENTIAL",
                error_message=(
                    f"未检测到环境变量 {key_env}，请在面板或 {request.env_file_path} 中配置。"
                ),
            )

        endpoint = f"{base_url}/chat/completions"
        body = {
            "model": model,
            "messages": [{"role": "user", "content": request.prompt}],
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        started = time.monotonic()
        raw_resp = ""
        error_code: str | None = None
        error_message: str | None = None
        status = "ok"
        exit_code = 0
        resp_obj: dict[str, Any] = {}

        effective_timeout = (
            min(t for t in (request.timeout, request.idle_timeout) if t > 0)
            if (request.timeout > 0 or request.idle_timeout > 0)
            else 300
        )
        limit_type: str | None = None
        try:
            with urllib.request.urlopen(req, timeout=effective_timeout) as resp:
                raw_resp = resp.read().decode("utf-8", errors="replace")
                resp_obj = json.loads(raw_resp)
        except urllib.error.HTTPError as exc:
            status = "error"
            exit_code = 1
            raw_resp = exc.read().decode("utf-8", errors="replace")
            error_code = f"HTTP_{exc.code}"
            error_message = f"HTTP {exc.code}: {raw_resp[:300]}"
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                status = "timeout"
                exit_code = -1
                error_code = "SUBAGENT_TIMEOUT"
                limit_type = "max_call_duration_sec"
                error_message = f"模型 HTTP 请求超时（>{effective_timeout}s）"
            else:
                status = "error"
                exit_code = 1
                error_code = "SUBAGENT_UNREACHABLE"
                error_message = f"模型服务端无法连接 ({endpoint}): {exc.reason}"
        except TimeoutError:
            status = "timeout"
            exit_code = -1
            error_code = "SUBAGENT_TIMEOUT"
            limit_type = "max_call_duration_sec"
            error_message = f"模型 HTTP 请求超时（>{effective_timeout}s）"
        except Exception as exc:  # noqa: BLE001
            status = "error"
            exit_code = 1
            error_code = "SUBAGENT_UNREACHABLE"
            error_message = f"模型调用失败: {exc}"

        duration_sec = round(time.monotonic() - started, 2)
        usage = _extract_openai_usage(resp_obj.get("usage"))
        final_text = ""
        choices = resp_obj.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message") if isinstance(choices[0], dict) else None
            if isinstance(msg, dict):
                final_text = str(msg.get("content") or "")

        log_dir = request.log_dir or (request.workdir / ".zero-g-logs")
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        log_path = log_dir / f"openai_{stamp}_{os.getpid()}.jsonl"
        log_lines = [
            json.dumps(
                {
                    "type": "delegate_meta",
                    "adapter": self.adapter_type,
                    "endpoint": endpoint,
                    "model": model,
                    "workdir": str(request.workdir),
                    "duration_sec": duration_sec,
                    "status": status,
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {"type": "http_response", "body": resp_obj if resp_obj else raw_resp},
                ensure_ascii=False,
            ),
        ]
        log_path.write_text("\n".join(log_lines) + "\n", encoding="utf-8")

        return ExecutionResult(
            status=status,
            exit_code=exit_code,
            session_id=request.session_id or resp_obj.get("id"),
            duration_sec=duration_sec,
            steps=1,
            usage=usage,
            final_message=truncate_text(final_text, request.max_chars, log_path),
            full_final_message=final_text,
            log_file=str(log_path),
            error_code=error_code,
            error_message=error_message,
            limit_type=limit_type,
            primary_agent_tip=(
                build_primary_agent_tip(error_code or "SUBAGENT_ERROR", error_message or "", limit_type=limit_type)
                if status != "ok"
                else None
            ),
        )

    def check_health(
        self,
        provider_cfg: dict[str, Any],
        env: dict[str, str],
    ) -> dict[str, Any]:
        base_url = str(provider_cfg.get("base_url") or "").strip()
        key_env = str(provider_cfg.get("api_key_env") or "").strip()
        is_local = any(h in base_url.lower() for h in ("localhost", "127.0.0.1", "0.0.0.0"))
        has_key = True if (not key_env or is_local) else bool(env.get(key_env, "").strip())
        return {
            "ready": bool(base_url and has_key),
            "base_url": base_url,
            "api_key_env": key_env,
            "api_key_configured": has_key,
        }
