#!/usr/bin/env python3
"""Zero-dependency ACP (Agent Client Protocol) JSON-RPC 2.0 stdio server for Zero-G Offload.

Compatible with Zed, JetBrains, and any ACP host speaking newline-delimited JSON-RPC 2.0
over stdin/stdout while sharing the exact same policy, provider, pricing, and telemetry ledger.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from zero_g_offload import __version__  # noqa: E402
from zero_g_offload.adapters import (  # noqa: E402
    ExecutionRequest,
    get_adapter,
)
from zero_g_offload.cli import _resolve_state_and_log_paths, build_doctor_report  # noqa: E402
from zero_g_offload.config import (  # noqa: E402
    load_defaults,
    load_env_vars,
    load_policy,
    load_roles,
)
from zero_g_offload.debug_log import debug_log  # noqa: E402
from zero_g_offload.policy_guard import evaluate_policy_guard  # noqa: E402
from zero_g_offload.pricing import calculate_cost, load_pricing  # noqa: E402
from zero_g_offload.prompts import build_prompt  # noqa: E402
from zero_g_offload.providers import get_provider, is_local_free_provider  # noqa: E402
from zero_g_offload.telemetry import (  # noqa: E402
    append_usage_record,
    detect_conversation_meta,
    load_usage_records,
    summarize_usage,
)

ACP_PROTOCOL_VERSION = 1
SERVER_INFO = {"name": "zero-g-offload", "version": __version__}


def _extract_prompt_text(params: dict[str, Any]) -> str:
    prompt = params.get("prompt")
    if isinstance(prompt, str):
        return prompt.strip()
    if isinstance(prompt, list):
        parts: list[str] = []
        for item in prompt:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts).strip()
    return str(params.get("task") or "").strip()


class AcpDispatcher:
    """Stateful JSON-RPC 2.0 request handler for ACP clients."""

    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, Any]] = {}

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        req_id = req.get("id")
        method = str(req.get("method") or "")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        try:
            result = self._dispatch(method, params)
            if req_id is None:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except ValueError as exc:
            if req_id is None:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:  # noqa: BLE001
            debug_log("acp", "rpc_error", {"method": method, "error": str(exc)})
            if req_id is None:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            return {
                "protocolVersion": ACP_PROTOCOL_VERSION,
                "agentInfo": SERVER_INFO,
                "agentCapabilities": {"loadSession": False},
                "supportedMethods": [
                    "initialize",
                    "session/new",
                    "session/prompt",
                    "zero_g/status",
                    "zero_g/policy",
                    "zero_g/usage",
                ],
            }

        if method == "session/new":
            sid = f"acp-{uuid.uuid4().hex[:12]}"
            cwd = str(Path(str(params.get("cwd") or ".")).resolve())
            provider_id = params.get("provider")
            self.sessions[sid] = {
                "cwd": cwd,
                "provider": str(provider_id) if provider_id else None,
                "subagent_session_id": None,
            }
            debug_log("acp", "session_new", {"sessionId": sid, "cwd": cwd})
            return {"sessionId": sid}

        if method == "zero_g/status":
            report, _code = build_doctor_report(live=bool(params.get("live", False)))
            return report

        if method == "zero_g/policy":
            return load_policy()

        if method == "zero_g/usage":
            pricing_cfg = load_pricing()
            return summarize_usage(load_usage_records(), pricing_cfg=pricing_cfg)

        if method == "session/prompt":
            return self._run_session_prompt(params)

        raise ValueError(f"Method not found: {method}")

    def _run_session_prompt(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionId") or "")
        sess = self.sessions.get(sid, {"cwd": str(Path(".").resolve()), "provider": None, "subagent_session_id": None})
        workdir = Path(str(params.get("cwd") or sess["cwd"])).resolve()
        task_text = _extract_prompt_text(params)
        if not task_text:
            raise ValueError("Empty prompt")

        policy = load_policy()
        roles = load_roles()
        defaults = load_defaults()
        role_name = str(params.get("role") or defaults.get("default_role", "coder"))
        if role_name not in roles:
            raise ValueError(f"Unknown role: {role_name}")
        role_cfg = roles[role_name]
        mode = str(params.get("mode") or role_cfg.get("mode") or defaults.get("default_mode", "workspace-write"))

        pricing_cfg = load_pricing()
        today_summary = summarize_usage(load_usage_records(), pricing_cfg=pricing_cfg)["today"]
        policy_block = evaluate_policy_guard(policy, today_summary, mode=mode)
        if policy_block is not None:
            return {
                "stopReason": "refusal",
                "error": policy_block["error_code"],
                "limit_type": policy_block["limit_type"],
                "recovery_scope": policy_block["recovery_scope"],
                "error_message": policy_block["error_message"],
                "primary_agent_tip": policy_block["primary_agent_tip"],
            }

        provider_id, provider_cfg = get_provider(params.get("provider") or sess.get("provider"))
        adapter = get_adapter(str(provider_cfg.get("adapter") or "dsh"))
        model_name = str(params.get("model") or provider_cfg.get("model") or "deepseek-flash")
        is_local_free = is_local_free_provider(provider_cfg, provider_id)

        policy_max_dur = int(policy.get("max_call_duration_sec", 600))
        call_timeout = policy_max_dur if policy_max_dur > 0 else int(defaults.get("timeout_sec", 600))
        idle_timeout = int(policy.get("idle_timeout_sec", 180))

        env, _src, env_path = load_env_vars()
        _state_path, log_dir = _resolve_state_and_log_paths(
            workdir,
            mode,
            defaults,
            explicit_state_file=None,
            explicit_log_dir=params.get("log_dir"),
        )
        prompt = build_prompt(
            task_text,
            role_cfg=role_cfg,
            is_resume=bool(sess.get("subagent_session_id")),
            mode=mode,
        )
        req = ExecutionRequest(
            workdir=workdir,
            prompt=prompt,
            mode=mode,
            session_id=sess.get("subagent_session_id"),
            log_dir=log_dir,
            timeout=call_timeout,
            idle_timeout=idle_timeout,
            max_chars=int(defaults.get("max_chars", 2500)),
            env_file_path=env_path,
            task_name=sid or "acp-task",
            role=role_name,
        )
        debug_log("acp", "session_prompt_start", {"sessionId": sid, "provider": provider_id, "model": model_name})
        exec_res = adapter.execute(req, provider_cfg, env)
        res_dict = exec_res.to_dict()
        cost_info = calculate_cost(
            res_dict["usage"],
            model=model_name,
            pricing_cfg=pricing_cfg,
            is_local_free=is_local_free,
        )

        if sid and res_dict.get("session_id"):
            sess["subagent_session_id"] = res_dict["session_id"]

        if res_dict.get("log_file"):
            cid, clabel = detect_conversation_meta(workdir, extra_search_dirs=[log_dir])
            append_usage_record(
                {
                    "conversation_id": cid,
                    "conversation_label": clabel,
                    "provider_id": provider_id,
                    "model": model_name,
                    "is_local_free": is_local_free,
                    "session_id": res_dict.get("session_id"),
                    "workdir": str(workdir),
                    "task_name": sid or "acp-task",
                    "role": role_name,
                    "mode": mode,
                    "status": res_dict["status"],
                    "steps": int(res_dict.get("steps") or 0),
                    "duration_sec": float(res_dict.get("duration_sec") or 0.0),
                    "usage": res_dict.get("usage") or {},
                    "cost": cost_info,
                    "log_file": res_dict["log_file"],
                }
            )

        resp: dict[str, Any] = {
            "stopReason": "end_turn" if res_dict["status"] == "ok" else "error",
            "output": res_dict.get("final_message", ""),
            "status": res_dict["status"],
            "provider_id": provider_id,
            "model": model_name,
            "usage": res_dict["usage"],
            "cost": cost_info,
        }
        for extra_key in ("error_code", "error_message", "limit_type", "recovery_scope", "primary_agent_tip"):
            if res_dict.get(extra_key):
                resp[extra_key] = res_dict[extra_key]
        return resp


def run_stdio_loop() -> None:
    """Serve newline-delimited JSON-RPC 2.0 ACP messages over stdin/stdout."""
    dispatcher = AcpDispatcher()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            err_resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        if isinstance(payload, dict):
            resp = dispatcher.handle_request(payload)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_loop()
