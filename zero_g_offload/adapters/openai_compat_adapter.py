"""Standard OpenAI-compatible HTTP API adapter with stateful sessions & mode-sandboxed tool loop."""

from __future__ import annotations

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import __version__
from ..config import resolve_readonly_logs_dir
from ..io_utils import CancellationEvent, atomic_write_text, ensure_log_dir, file_lock
from ..prompts import build_chat_messages
from ..runner import truncate_text
from .base import (
    ExecutionRequest,
    ExecutionResult,
    SubagentAdapter,
    TokenUsage,
    build_primary_agent_tip,
    get_recovery_scope,
)
from .sandbox_tools import SandboxContext, execute_sandbox_tool, get_openai_tools_schema

_RETRYABLE_HTTP_CODES = {429, 502, 503, 504}
_SAFE_SID_RE = re.compile(r"[^A-Za-z0-9_.\-]+")


class _CancellableHandler(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    """Keep urllib's HTTP, TLS and proxy handling and register the connected socket before sending."""

    def __init__(self, cancel_event: CancellationEvent) -> None:
        super().__init__()
        self.cancel_event = cancel_event

    def do_open(self, http_class, req, **kwargs):
        cancel_event = self.cancel_event

        class Connection(http_class):
            def connect(self):
                super().connect()
                cancel_event.watch_socket(self.sock)

        return super().do_open(Connection, req, **kwargs)


def _safe_session_filename(session_id: str) -> str:
    cleaned = _SAFE_SID_RE.sub("_", session_id.strip()).strip("._") or "session"
    return f"{cleaned[:96]}.json"


def _session_file_path(log_dir: Path, session_id: str) -> Path:
    return log_dir / "sessions" / _safe_session_filename(session_id)


def _load_session_messages(log_dir: Path, session_id: str) -> list[dict[str, str]]:
    candidates = [
        _session_file_path(log_dir, session_id),
        _session_file_path(resolve_readonly_logs_dir(), session_id),
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        msgs = data.get("messages") if isinstance(data, dict) else None
        if isinstance(msgs, list):
            return [
                {"role": str(m["role"]), "content": str(m["content"])}
                for m in msgs
                if isinstance(m, dict) and m.get("role") in ("system", "user", "assistant")
            ]
    return []


def _save_session_messages(
    log_dir: Path,
    session_id: str,
    model: str,
    messages: list[dict[str, str]],
) -> Path:
    target = _session_file_path(log_dir, session_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "session_id": session_id,
        "model": model,
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "messages": messages,
    }
    with file_lock(target):
        atomic_write_text(target, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return target


def _extract_openai_usage(raw_usage: Any) -> TokenUsage:
    if not isinstance(raw_usage, dict):
        return TokenUsage()
    prompt_tokens = max(0, int(raw_usage.get("prompt_tokens") or raw_usage.get("input_tokens") or 0))
    output_tokens = max(0, int(raw_usage.get("completion_tokens") or raw_usage.get("output_tokens") or 0))
    details = raw_usage.get("prompt_tokens_details")
    cached = 0
    if isinstance(details, dict):
        cached = int(details.get("cached_tokens") or 0)
    if not cached:
        cached = int(raw_usage.get("prompt_cache_hit_tokens") or 0)
    cached = max(0, cached)
    uncached_input = max(0, prompt_tokens - cached) if cached <= prompt_tokens else prompt_tokens
    total_tokens = max(0, int(raw_usage.get("total_tokens") or (prompt_tokens + output_tokens)))
    return TokenUsage(
        input_tokens=uncached_input,
        output_tokens=output_tokens,
        cache_read_tokens=cached,
        cache_write_tokens=0,
        total_tokens=total_tokens,
    )


def _add_usage(total: TokenUsage, step: TokenUsage) -> None:
    total.input_tokens += step.input_tokens
    total.output_tokens += step.output_tokens
    total.cache_read_tokens += step.cache_read_tokens
    total.cache_write_tokens += step.cache_write_tokens
    total.total_tokens += step.total_tokens


class OpenAICompatAdapter(SubagentAdapter):
    """Adapter for any OpenAI-compatible /chat/completions endpoint with sandboxed tool calling."""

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
            err_msg = f"未检测到环境变量 {key_env}，请在面板或 {request.env_file_path} 中配置。"
            return ExecutionResult(
                status="error",
                exit_code=1,
                error_code="MISSING_CREDENTIAL",
                error_message=err_msg,
                recovery_scope="session",
                primary_agent_tip=build_primary_agent_tip("MISSING_CREDENTIAL", err_msg),
            )

        log_dir = request.log_dir or (request.workdir / ".zero-g-logs")
        ensure_log_dir(log_dir)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        log_path = log_dir / f"openai_{stamp}_{os.getpid()}.jsonl"

        session_id = request.session_id or f"oa-{uuid.uuid4().hex[:12]}"
        prior_messages = _load_session_messages(log_dir, session_id) if request.session_id else []
        if request.on_session_id is not None:
            try:
                request.on_session_id(session_id, str(log_path))
            except Exception:  # noqa: BLE001
                pass

        if request.raw_task_text is not None:
            chat_messages = build_chat_messages(
                request.raw_task_text,
                request.role_cfg,
                raw_prompt=request.raw_prompt,
                mode=request.mode,
                prior_messages=prior_messages,
            )
        else:
            chat_messages = [*prior_messages, {"role": "user", "content": request.prompt}]

        endpoint = f"{base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"zero-g-offload/{__version__}",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        if request.enable_tools is not None:
            use_tools = bool(request.enable_tools)
        else:
            use_tools = (
                not request.raw_prompt
                and provider_cfg.get("enable_tools", True) is not False
                and request.task_name != "doctor-live"
            )
        tools_schema = get_openai_tools_schema(request.mode) if use_tools else []
        max_steps = max(1, int(provider_cfg.get("max_tool_steps") or 15))
        use_max_completion_tokens = False
        sandbox_ctx = SandboxContext(
            request.workdir,
            mode=request.mode,
            add_dirs=request.add_dirs,
            env=env,
            cancel_event=request.cancel_event,
        )

        started = time.monotonic()
        effective_timeout = (
            min(t for t in (request.timeout, request.idle_timeout) if t > 0)
            if (request.timeout > 0 or request.idle_timeout > 0)
            else 300
        )

        working_messages: list[dict[str, Any]] = list(chat_messages)
        accum_usage = TokenUsage()
        steps_count = 0
        final_text = ""
        status = "ok"
        exit_code = 0
        error_code: str | None = None
        error_message: str | None = None
        limit_type: str | None = None
        urlopen = urllib.request.urlopen
        if isinstance(request.cancel_event, CancellationEvent):
            urlopen = urllib.request.build_opener(_CancellableHandler(request.cancel_event)).open

        with log_path.open("w", encoding="utf-8") as log_fh:
            def _write_log(obj: dict[str, Any]) -> None:
                log_fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
                log_fh.flush()

            _write_log(
                {
                    "type": "delegate_meta",
                    "adapter": self.adapter_type,
                    "endpoint": endpoint,
                    "model": model,
                    "workdir": str(request.workdir),
                    "task_name": request.task_name,
                    "role": request.role,
                    "mode": request.mode,
                    "session_id": session_id,
                    "tools_enabled": use_tools,
                    "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
            )

            while not sandbox_ctx.cancelled():
                elapsed = time.monotonic() - started
                if request.timeout > 0 and elapsed >= request.timeout:
                    status = "timeout"
                    exit_code = -1
                    error_code = "SUBAGENT_TIMEOUT"
                    limit_type = "max_call_duration_sec"
                    error_message = f"模型调用超过单次时长上限（>{request.timeout}s）"
                    break

                remaining_total = (request.timeout - elapsed) if request.timeout > 0 else effective_timeout
                req_timeout = max(1.0, min(float(effective_timeout), float(remaining_total)))

                body: dict[str, Any] = {
                    "model": model,
                    "messages": working_messages,
                }
                if use_tools and tools_schema:
                    body["tools"] = tools_schema
                if request.max_output_tokens is not None and request.max_output_tokens > 0:
                    token_key = "max_completion_tokens" if use_max_completion_tokens else "max_tokens"
                    body[token_key] = int(request.max_output_tokens)

                payload_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
                raw_resp = ""
                resp_obj: dict[str, Any] = {}
                restarted_loop = False

                for attempt in range(2):
                    if sandbox_ctx.cancelled():
                        break
                    req_obj = urllib.request.Request(
                        endpoint,
                        data=payload_bytes,
                        headers=headers,
                        method="POST",
                    )
                    status = "ok"
                    exit_code = 0
                    error_code = None
                    error_message = None
                    limit_type = None
                    try:
                        with urlopen(req_obj, timeout=req_timeout) as resp:
                            raw_resp = resp.read().decode("utf-8", errors="replace")
                            resp_obj = json.loads(raw_resp)
                        break
                    except urllib.error.HTTPError as exc:
                        status = "error"
                        exit_code = 1
                        with exc:
                            try:
                                raw_resp = exc.read().decode("utf-8", errors="replace")
                            except (OSError, http.client.HTTPException):
                                raw_resp = ""
                        if sandbox_ctx.cancelled():
                            break
                        error_code = f"HTTP_{exc.code}"
                        error_message = f"HTTP {exc.code}: {raw_resp[:300]}"
                        if exc.code == 400 and "max_completion_tokens" in raw_resp and "max_tokens" in body and not use_max_completion_tokens:
                            use_max_completion_tokens = True
                            restarted_loop = True
                            break
                        if steps_count == 0 and exc.code in (400, 422) and "tools" in body:
                            use_tools = False
                            tools_schema = []
                            _write_log({"type": "tools_fallback", "reason": error_code, "detail": raw_resp[:200]})
                            restarted_loop = True
                            break
                        if attempt == 0 and exc.code in _RETRYABLE_HTTP_CODES:
                            if request.cancel_event is not None:
                                if request.cancel_event.wait(1.0):
                                    break
                            else:
                                time.sleep(1.0)
                            continue
                        break
                    except urllib.error.URLError as exc:
                        if isinstance(exc.reason, TimeoutError):
                            status = "timeout"
                            exit_code = -1
                            error_code = "SUBAGENT_TIMEOUT"
                            limit_type = "max_call_duration_sec"
                            error_message = f"模型 HTTP 请求超时（>{int(req_timeout)}s）"
                        else:
                            status = "error"
                            exit_code = 1
                            error_code = "SUBAGENT_UNREACHABLE"
                            error_message = f"模型服务端无法连接 ({endpoint}): {exc.reason}"
                        break
                    except TimeoutError:
                        status = "timeout"
                        exit_code = -1
                        error_code = "SUBAGENT_TIMEOUT"
                        limit_type = "max_call_duration_sec"
                        error_message = f"模型 HTTP 请求超时（>{int(req_timeout)}s）"
                        break
                    except Exception as exc:  # noqa: BLE001
                        status = "error"
                        exit_code = 1
                        error_code = "SUBAGENT_UNREACHABLE"
                        error_message = f"模型调用失败: {exc}"
                        break

                if sandbox_ctx.cancelled() and not resp_obj:
                    break
                if restarted_loop:
                    continue

                if status != "ok":
                    _write_log({"type": "http_response", "body": resp_obj if resp_obj else raw_resp})
                    break

                steps_count += 1
                step_usage = _extract_openai_usage(resp_obj.get("usage"))
                _add_usage(accum_usage, step_usage)
                _write_log({"type": "http_response", "step": steps_count, "body": resp_obj})
                _write_log(
                    {
                        "type": "status",
                        "phase": "step_end",
                        "step": steps_count,
                        "usage": step_usage.to_dict(),
                    }
                )
                if request.on_progress is not None:
                    try:
                        request.on_progress(
                            steps_count,
                            round(time.monotonic() - started, 1),
                            accum_usage.input_tokens + accum_usage.output_tokens,
                        )
                    except Exception:  # noqa: BLE001
                        pass

                if sandbox_ctx.cancelled():
                    break
                choices = resp_obj.get("choices")
                msg = (choices[0].get("message") if isinstance(choices[0], dict) else None) if (isinstance(choices, list) and choices) else None
                tool_calls = msg.get("tool_calls") if isinstance(msg, dict) else None
                if use_tools and isinstance(tool_calls, list) and tool_calls:
                    if steps_count >= max_steps:
                        final_text = str(msg.get("content") or f"[达到工具调用步数上限 {max_steps}，已停止继续调用]")
                        break
                    assistant_tool_msg: dict[str, Any] = {
                        "role": "assistant",
                        "content": msg.get("content") if msg.get("content") is not None else "",
                        "tool_calls": tool_calls,
                    }
                    if "reasoning_content" in msg and msg.get("reasoning_content") is not None:
                        assistant_tool_msg["reasoning_content"] = msg["reasoning_content"]
                    working_messages.append(assistant_tool_msg)
                    for tc in tool_calls:
                        if sandbox_ctx.cancelled():
                            break
                        tc_id = str(tc.get("id") or f"call_{steps_count}_{uuid.uuid4().hex[:6]}") if isinstance(tc, dict) else f"call_{steps_count}"
                        fn_obj = tc.get("function") if isinstance(tc, dict) and isinstance(tc.get("function"), dict) else {}
                        fn_name = str(fn_obj.get("name") or "")
                        fn_args = fn_obj.get("arguments")
                        tool_out = execute_sandbox_tool(sandbox_ctx, fn_name, fn_args)
                        _write_log(
                            {
                                "type": "tool_step",
                                "step": steps_count,
                                "tool": fn_name,
                                "result_preview": tool_out[:400],
                            }
                        )
                        working_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc_id,
                                "content": tool_out,
                            }
                        )
                    continue

                final_text = str(msg.get("content") or "") if isinstance(msg, dict) else ""
                break

            if sandbox_ctx.cancelled():
                status = "cancelled"
                exit_code = -1
                error_code = "SUBAGENT_CANCELLED"
                error_message = "已取消模型请求和后续工具调用"
                limit_type = None
                final_text = ""
            duration_sec = round(time.monotonic() - started, 2)
            if status == "ok":
                updated_messages = [*chat_messages, {"role": "assistant", "content": final_text}]
                _save_session_messages(log_dir, session_id, model, updated_messages)

            timeout_reason = (
                "cancelled" if status == "cancelled"
                else ("total" if status == "timeout" else None)
            )
            _write_log(
                {
                    "type": "delegate_end",
                    "exit_code": exit_code,
                    "timed_out": status == "timeout",
                    "timeout_reason": timeout_reason,
                    "duration_sec": duration_sec,
                    "session_id": session_id,
                    "steps": steps_count,
                }
            )

        return ExecutionResult(
            status=status,
            exit_code=exit_code,
            session_id=session_id,
            duration_sec=duration_sec,
            steps=max(1, steps_count) if status == "ok" else steps_count,
            usage=accum_usage,
            final_message=truncate_text(final_text, request.max_chars, log_path),
            full_final_message=final_text,
            log_file=str(log_path),
            error_code=error_code,
            error_message=error_message,
            limit_type=limit_type,
            recovery_scope=get_recovery_scope(error_code or "SUBAGENT_ERROR", limit_type) if status != "ok" else None,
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
