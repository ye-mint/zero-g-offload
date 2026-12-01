"""Subprocess runner for dsh headless, NDJSON event/usage parsing, and log persistence."""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import resolve_dsh_binary


def truncate_text(text: str, max_chars: int, log_file: Path) -> str:
    """Truncate oversized final messages while pointing to the full JSONL log."""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    notice = f"\n... [已截断，完整内容请查看日志: {log_file}]"
    if len(notice) >= max_chars:
        short_notice = "... [已截断，请查看日志]"
        return short_notice[:max_chars]
    keep = max_chars - len(notice)
    return text[:keep].rstrip() + notice


def parse_ndjson_events(raw_stdout: str) -> dict[str, Any]:
    """Extract session_id, step count, accumulated token usage, final text, and errors."""
    session_id: str | None = None
    steps = 0
    final_text = ""
    error_code: str | None = None
    error_message: str | None = None
    usage = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "total_tokens": 0,
    }

    for line in raw_stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            continue

        if not isinstance(event, dict):
            continue

        evt_session = event.get("sessionId") or event.get("session_id")
        if isinstance(evt_session, str) and evt_session:
            session_id = evt_session

        evt_type = event.get("type")
        if evt_type == "status":
            if event.get("phase") == "step_end":
                steps += 1
                step_usage = event.get("usage")
                if isinstance(step_usage, dict):
                    usage["input_tokens"] += int(step_usage.get("inputTokens") or 0)
                    usage["output_tokens"] += int(step_usage.get("outputTokens") or 0)
                    usage["cache_read_tokens"] += int(step_usage.get("cacheReadTokens") or 0)
                    usage["total_tokens"] += int(step_usage.get("totalTokens") or 0)
            reason = event.get("reason")
            if isinstance(reason, dict) and reason.get("kind") == "error":
                err = reason.get("error")
                if isinstance(err, dict):
                    error_code = err.get("code") or error_code
                    error_message = err.get("message") or error_message
        elif evt_type == "final":
            text = event.get("text")
            if isinstance(text, str):
                final_text = text
            reason = event.get("reason")
            if isinstance(reason, dict) and reason.get("kind") == "error":
                err = reason.get("error")
                if isinstance(err, dict):
                    error_code = err.get("code") or error_code
                    error_message = err.get("message") or error_message

    return {
        "session_id": session_id,
        "steps": steps,
        "usage": usage,
        "final_text": final_text,
        "error_code": error_code,
        "error_message": error_message,
    }


def write_log_file(
    log_dir: Path,
    raw_stdout: str,
    raw_stderr: str,
    meta: dict[str, Any],
) -> Path:
    """Write invocation metadata, full NDJSON stdout, and stderr to a .jsonl file."""
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    log_path = log_dir / f"dsh_{stamp}_{os.getpid()}.jsonl"

    lines = [json.dumps({"type": "delegate_meta", **meta}, ensure_ascii=False)]
    if raw_stdout.strip():
        lines.extend(raw_stdout.splitlines())
    if raw_stderr.strip():
        lines.append(
            json.dumps({"type": "delegate_stderr", "text": raw_stderr}, ensure_ascii=False)
        )

    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log_path


def run_dsh_task(
    *,
    workdir: Path,
    prompt: str,
    env: dict[str, str],
    profile: str = "headless",
    mode: str = "workspace-write",
    add_dirs: list[str] | None = None,
    patch_paths: list[str] | None = None,
    session_id: str | None = None,
    log_dir: Path | None = None,
    timeout: int = 300,
    max_chars: int = 2500,
    env_file_path: Path | None = None,
    task_name: str | None = None,
    role: str | None = None,
) -> dict[str, Any]:
    """Execute dsh headless via UTF-8 stdin and return a compact summary dict."""
    dsh_bin = resolve_dsh_binary(env)
    if not dsh_bin:
        return {
            "status": "error",
            "exit_code": 2,
            "error_code": "DSH_NOT_FOUND",
            "error_message": "未找到 dsh 可执行文件，请检查 DeepSeek Harness 安装或设置 DSH_BIN。",
        }

    resolved_log_dir = log_dir or (workdir / ".zero-g-logs")
    cmd: list[str] = [dsh_bin, "--profile", profile]
    for patch_path in patch_paths or []:
        cmd.extend(["--patch", str(Path(patch_path).resolve())])
    cmd.extend(
        [
            "--json",
            "--permission-mode",
            mode,
            "--approval-policy",
            "never",
        ]
    )
    if session_id:
        cmd.extend(["--session-id", session_id])
    for extra_dir in add_dirs or []:
        cmd.extend(["--add-dir", str(Path(extra_dir).resolve())])
    cmd.append("-")

    started = time.monotonic()
    timed_out = False
    exit_code = 1
    raw_stdout = ""
    raw_stderr = ""

    try:
        proc = subprocess.run(
            cmd,
            input=prompt.encode("utf-8"),
            capture_output=True,
            cwd=str(workdir),
            env=env,
            timeout=timeout,
            check=False,
        )
        exit_code = proc.returncode
        raw_stdout = proc.stdout.decode("utf-8", errors="replace")
        raw_stderr = proc.stderr.decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = -1
        raw_stdout = (exc.stdout or b"").decode("utf-8", errors="replace")
        raw_stderr = (exc.stderr or b"").decode("utf-8", errors="replace")
    except OSError as exc:
        raw_stderr = str(exc)

    duration_sec = round(time.monotonic() - started, 2)
    parsed = parse_ndjson_events(raw_stdout)
    log_file = write_log_file(
        resolved_log_dir,
        raw_stdout,
        raw_stderr,
        meta={
            "workdir": str(workdir),
            "profile": profile,
            "mode": mode,
            "task_name": task_name,
            "role": role,
            "session_id_arg": session_id,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "duration_sec": duration_sec,
        },
    )

    error_code = parsed["error_code"]
    error_message = parsed["error_message"]

    if timed_out:
        status = "timeout"
        error_code = error_code or "TIMEOUT"
        error_message = error_message or f"dsh 执行超时（>{timeout}s）"
    elif exit_code == 0 and not error_code:
        status = "ok"
    else:
        status = "error"

    if error_code == "MISSING_CREDENTIAL":
        env_hint = f"（推荐写入: {env_file_path}）" if env_file_path else ""
        error_message = (
            (error_message or "")
            + f" [提示: 请设置 DEEPSEEK_API_KEY 环境变量或在 .env 文件中填写{env_hint}]"
        )

    result: dict[str, Any] = {
        "status": status,
        "exit_code": exit_code,
        "session_id": parsed["session_id"] or session_id,
        "duration_sec": duration_sec,
        "steps": parsed["steps"],
        "usage": parsed["usage"],
        "final_message": truncate_text(parsed["final_text"], max_chars, log_file),
        "log_file": str(log_file),
    }
    if error_code:
        result["error_code"] = error_code
    if error_message:
        result["error_message"] = error_message
    if status != "ok" and raw_stderr.strip():
        stderr_lines = [ln for ln in raw_stderr.strip().splitlines() if ln.strip()]
        result["stderr_tail"] = "\n".join(stderr_lines[-5:])

    return result
