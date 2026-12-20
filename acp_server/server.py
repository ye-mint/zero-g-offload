#!/usr/bin/env python3
"""Zero-dependency ACP (Agent Client Protocol) JSON-RPC 2.0 stdio server for Zero-G Offload.

Compatible with Zed, JetBrains, and any ACP host speaking newline-delimited JSON-RPC 2.0
over stdin/stdout while sharing the exact same policy, provider, pricing, and telemetry ledger.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from datetime import datetime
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
from zero_g_offload.cli import (  # noqa: E402
    _resolve_state_and_log_paths,
    build_doctor_report,
    try_failover_execute,
)
from zero_g_offload.config import (  # noqa: E402
    FRAMEWORK_ROOT,
    load_defaults,
    load_env_vars,
    load_policy,
    load_roles,
)
from zero_g_offload.debug_log import debug_log  # noqa: E402
from zero_g_offload.io_utils import atomic_write_text, file_lock  # noqa: E402
from zero_g_offload.policy_guard import evaluate_policy_guard  # noqa: E402
from zero_g_offload.pricing import calculate_cost, load_pricing  # noqa: E402
from zero_g_offload.prompts import build_prompt  # noqa: E402
from zero_g_offload.providers import (  # noqa: E402
    get_provider,
    is_local_free_provider,
    list_providers_with_status,
    load_providers,
)
from zero_g_offload.telemetry import (  # noqa: E402
    append_usage_record,
    detect_conversation_meta,
    load_usage_records,
    summarize_usage,
)

ACP_PROTOCOL_VERSION = 1
SERVER_INFO = {"name": "zero-g-offload", "version": __version__}


def _resolve_acp_sessions_file() -> Path:
    override = os.environ.get("DSH_ACP_SESSIONS_FILE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return FRAMEWORK_ROOT / "data" / "acp_sessions.json"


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
    """Stateful JSON-RPC 2.0 request handler for ACP clients with persisted sessions."""

    def __init__(self, sessions_file: Path | None = None) -> None:
        self._explicit_sessions_file = sessions_file
        self._lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self.sessions: dict[str, dict[str, Any]] = self._load_sessions()

    def _sessions_path(self) -> Path:
        return self._explicit_sessions_file or _resolve_acp_sessions_file()

    def _load_sessions(self) -> dict[str, dict[str, Any]]:
        path = self._sessions_path()
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if isinstance(raw, dict) and isinstance(raw.get("sessions"), dict):
            return {
                str(k): dict(v)
                for k, v in raw["sessions"].items()
                if isinstance(v, dict)
            }
        return {}

    def _save_sessions(self) -> None:
        path = self._sessions_path()
        payload = {
            "version": 1,
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "sessions": self.sessions,
        }
        with file_lock(path):
            atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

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
                "agentCapabilities": {"loadSession": True},
                "supportedMethods": [
                    "initialize",
                    "session/new",
                    "session/load",
                    "session/cancel",
                    "session/prompt",
                    "zero_g/status",
                    "zero_g/policy",
                    "zero_g/usage",
                    "zero_g/providers",
                    "zero_g/preflight",
                ],
            }

        if method == "session/new":
            sid = f"acp-{uuid.uuid4().hex[:12]}"
            cwd = str(Path(str(params.get("cwd") or ".")).resolve())
            provider_id = params.get("provider")
            now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
            sess = {
                "cwd": cwd,
                "provider": str(provider_id) if provider_id else None,
                "subagent_session_id": None,
                "turns": 0,
                "role": str(params.get("role") or ""),
                "mode": str(params.get("mode") or ""),
                "updated_at": now_iso,
            }
            with self._lock:
                self.sessions[sid] = sess
                self._save_sessions()
            debug_log("acp", "session_new", {"sessionId": sid, "cwd": cwd})
            return {"sessionId": sid}

        if method == "session/load":
            sid = str(params.get("sessionId") or "").strip()
            if not sid:
                raise ValueError("Missing sessionId")
            with self._lock:
                if sid not in self.sessions:
                    self.sessions = self._load_sessions()
                sess = self.sessions.get(sid)
            if sess is None:
                raise ValueError(f"Unknown sessionId: {sid}")
            return {"sessionId": sid, **sess}

        if method == "session/cancel":
            sid = str(params.get("sessionId") or "").strip()
            if not sid:
                raise ValueError("Missing sessionId")
            with self._lock:
                ev = self._cancel_events.get(sid)
                if ev is not None:
                    ev.set()
            debug_log("acp", "session_cancel", {"sessionId": sid, "active": ev is not None})
            return {"cancelled": True, "sessionId": sid}

        if method == "zero_g/status":
            report, _code = build_doctor_report(live=bool(params.get("live", False)))
            return report

        if method == "zero_g/policy":
            return load_policy()

        if method == "zero_g/usage":
            pricing_cfg = load_pricing()
            return summarize_usage(load_usage_records(), pricing_cfg=pricing_cfg)

        if method == "zero_g/providers":
            env, _src, _env_path = load_env_vars()
            active_pid, items = list_providers_with_status(env)
            fb_pid = str(load_providers().get("fallback_provider") or "")
            return {
                "active_provider": active_pid,
                "fallback_provider": fb_pid,
                "providers": items,
            }

        if method == "zero_g/preflight":
            return self._run_preflight(params)

        if method == "session/prompt":
            return self._run_session_prompt(params)

        raise ValueError(f"Method not found: {method}")

    def _run_preflight(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionId") or "")
        sess = self.sessions.get(sid, {"cwd": str(Path(".").resolve()), "provider": None, "turns": 0})
        policy = load_policy()
        roles = load_roles()
        defaults = load_defaults()
        explicit_role = str(params.get("role") or "").strip()
        explicit_mode = str(params.get("mode") or "").strip()
        role_name = explicit_role or str(sess.get("role") or defaults.get("default_role", "coder"))
        if role_name not in roles:
            raise ValueError(f"Unknown role: {role_name}")
        role_cfg = roles[role_name]
        if explicit_mode:
            mode = explicit_mode
        elif explicit_role and explicit_role != str(sess.get("role") or ""):
            mode = str(role_cfg.get("mode") or defaults.get("default_mode", "workspace-write"))
        else:
            mode = str(sess.get("mode") or role_cfg.get("mode") or defaults.get("default_mode", "workspace-write"))
        task_text = _extract_prompt_text(params)

        pricing_cfg = load_pricing()
        today_summary = summarize_usage(load_usage_records(), pricing_cfg=pricing_cfg)["today"]
        policy_block = evaluate_policy_guard(
            policy,
            today_summary,
            mode=mode,
            task_name=sid or None,
            task_turns=int(sess.get("turns") or 0),
        )
        provider_id, provider_cfg = get_provider(params.get("provider") or sess.get("provider"), role=role_name)
        adapter = get_adapter(str(provider_cfg.get("adapter") or "dsh"))
        env, _src, _env_path = load_env_vars()
        provider_health = adapter.check_health(provider_cfg, env)
        model_name = str(params.get("model") or provider_cfg.get("model") or "deepseek-flash")
        prompt_preview = build_prompt(
            task_text,
            role_cfg=role_cfg,
            is_resume=bool(sess.get("subagent_session_id")),
            raw_prompt=bool(params.get("raw_prompt", False)),
            mode=mode,
        ) if task_text else ""
        ready = bool(provider_health.get("ready") and policy_block is None)
        return {
            "dry_run": True,
            "ready": ready,
            "policy_passed": policy_block is None,
            "policy_block": policy_block,
            "provider_id": provider_id,
            "adapter": str(provider_cfg.get("adapter") or "dsh"),
            "model": model_name,
            "is_local_free": is_local_free_provider(provider_cfg, provider_id),
            "role": role_name,
            "mode": mode,
            "estimated_prompt_chars": len(prompt_preview),
            "estimated_prompt_tokens": max(1, (len(prompt_preview) + 3) // 4) if prompt_preview else 0,
            "provider_health": provider_health,
        }

    def _run_session_prompt(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionId") or "")
        with self._lock:
            if sid and sid not in self.sessions:
                self.sessions = self._load_sessions()
            sess = dict(
                self.sessions.get(
                    sid,
                    {"cwd": str(Path(".").resolve()), "provider": None, "subagent_session_id": None, "turns": 0},
                )
            )
        workdir = Path(str(params.get("cwd") or sess["cwd"])).resolve()
        task_text = _extract_prompt_text(params)
        if not task_text:
            raise ValueError("Empty prompt")

        policy = load_policy()
        roles = load_roles()
        defaults = load_defaults()
        explicit_role = str(params.get("role") or "").strip()
        explicit_mode = str(params.get("mode") or "").strip()
        role_name = explicit_role or str(sess.get("role") or defaults.get("default_role", "coder"))
        if role_name not in roles:
            raise ValueError(f"Unknown role: {role_name}")
        role_cfg = roles[role_name]
        if explicit_mode:
            mode = explicit_mode
        elif explicit_role and explicit_role != str(sess.get("role") or ""):
            mode = str(role_cfg.get("mode") or defaults.get("default_mode", "workspace-write"))
        else:
            mode = str(sess.get("mode") or role_cfg.get("mode") or defaults.get("default_mode", "workspace-write"))
        raw_prompt = bool(params.get("raw_prompt", False))
        prev_turns = int(sess.get("turns") or 0)
        is_resume = bool(sess.get("subagent_session_id"))

        pricing_cfg = load_pricing()
        today_summary = summarize_usage(load_usage_records(), pricing_cfg=pricing_cfg)["today"]
        policy_block = evaluate_policy_guard(
            policy,
            today_summary,
            mode=mode,
            task_name=sid or None,
            task_turns=prev_turns,
        )
        if policy_block is not None:
            return {
                "stopReason": "refusal",
                "error": policy_block["error_code"],
                "limit_type": policy_block["limit_type"],
                "recovery_scope": policy_block["recovery_scope"],
                "error_message": policy_block["error_message"],
                "primary_agent_tip": policy_block["primary_agent_tip"],
            }

        provider_id, provider_cfg = get_provider(params.get("provider") or sess.get("provider"), role=role_name)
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
            is_resume=is_resume,
            raw_prompt=raw_prompt,
            mode=mode,
        )
        cancel_event = threading.Event()
        if sid:
            with self._lock:
                self._cancel_events[sid] = cancel_event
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
            model_override=params.get("model"),
            cancel_event=cancel_event,
            raw_task_text=task_text,
            role_cfg=dict(role_cfg),
            raw_prompt=raw_prompt,
        )
        debug_log("acp", "session_prompt_start", {"sessionId": sid, "provider": provider_id, "model": model_name})
        failover_from: str | None = None
        try:
            exec_res = adapter.execute(req, provider_cfg, env)
            exec_res, provider_id, provider_cfg, failover_from = try_failover_execute(
                exec_result=exec_res,
                req=req,
                provider_id=provider_id,
                provider_cfg=provider_cfg,
                env=env,
                is_resume=is_resume,
                explicit_model=params.get("model"),
                fallback_override=params.get("fallback_provider"),
                cancel_event=cancel_event,
                component="acp",
            )
            if failover_from:
                model_name = str(provider_cfg.get("model") or model_name)
                is_local_free = is_local_free_provider(provider_cfg, provider_id)
        finally:
            if sid:
                with self._lock:
                    if self._cancel_events.get(sid) is cancel_event:
                        del self._cancel_events[sid]

        res_dict = exec_res.to_dict()
        cost_info = calculate_cost(
            res_dict["usage"],
            model=model_name,
            pricing_cfg=pricing_cfg,
            is_local_free=is_local_free,
        )

        if sid:
            with self._lock:
                stored = self.sessions.setdefault(sid, sess)
                stored["cwd"] = str(workdir)
                stored["role"] = role_name
                stored["mode"] = mode
                if res_dict.get("session_id"):
                    stored["subagent_session_id"] = res_dict["session_id"]
                if res_dict.get("log_file"):
                    stored["turns"] = int(stored.get("turns") or 0) + 1
                stored["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
                self._save_sessions()

        if res_dict.get("log_file"):
            cid, clabel = detect_conversation_meta(workdir, extra_search_dirs=[log_dir])
            rec: dict[str, Any] = {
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
            if failover_from:
                rec["failover_from"] = failover_from
            if res_dict.get("error_code"):
                rec["error_code"] = res_dict["error_code"]
            append_usage_record(rec)

        resp: dict[str, Any] = {
            "stopReason": "end_turn" if res_dict["status"] == "ok" else "error",
            "output": res_dict.get("final_message", ""),
            "status": res_dict["status"],
            "provider_id": provider_id,
            "model": model_name,
            "usage": res_dict["usage"],
            "cost": cost_info,
        }
        if failover_from:
            resp["failover_from"] = failover_from
        for extra_key in ("error_code", "error_message", "limit_type", "recovery_scope", "primary_agent_tip"):
            if res_dict.get(extra_key):
                resp[extra_key] = res_dict[extra_key]
        return resp


def run_stdio_loop() -> None:
    """Serve newline-delimited JSON-RPC 2.0 ACP messages over stdin/stdout."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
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
