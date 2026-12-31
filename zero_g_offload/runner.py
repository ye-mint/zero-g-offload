"""Subprocess runner for dsh headless, NDJSON event/usage parsing, and log persistence."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .adapters.base import build_primary_agent_tip, get_recovery_scope
from .config import resolve_dsh_binary
from .io_utils import ensure_log_dir


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    """Terminate the subprocess and its descendants cleanly across platforms."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run_process_with_idle_timeout(
    cmd: list[str],
    *,
    input_bytes: bytes,
    cwd: Path,
    env: dict[str, str],
    timeout_sec: int,
    idle_timeout_sec: int,
    on_stdout_line: Any = None,
    on_stderr_line: Any = None,
    cancel_event: threading.Event | None = None,
) -> tuple[int, str, str, str | None]:
    """Run subprocess enforcing max duration, idle no-output circuit breakers, and live line hooks.

    Returns (exit_code, raw_stdout, raw_stderr, timeout_reason) where timeout_reason
    is None, 'total', 'idle', or 'cancelled'.
    """
    if cancel_event is not None and cancel_event.is_set():
        return -1, "", "", "cancelled"
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(cwd),
        # Both ends of these pipes use UTF-8, even if the host set a legacy
        # console encoding. Limit the override to the child process.
        env={**env, "PYTHONIOENCODING": "utf-8"},
        bufsize=0,
        start_new_session=os.name == "posix",
    )

    def _feed_stdin() -> None:
        # A full pipe must not block the timeout monitor or the stdout/stderr pumps.
        if proc.stdin is None:
            return
        try:
            with proc.stdin:
                remaining = memoryview(input_bytes)
                while remaining:
                    written = proc.stdin.write(remaining)
                    if not written:
                        break
                    remaining = remaining[written:]
        except OSError:
            pass

    started = time.monotonic()
    last_activity = started
    lock = threading.Lock()
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _emit_line(cb: Any, line_bytes: bytearray) -> None:
        if cb is None:
            return
        text = line_bytes.decode("utf-8", errors="replace").rstrip("\r\n")
        if text:
            try:
                cb(text)
            except Exception:  # noqa: BLE001
                pass

    def _pump(stream: Any, target: list[bytes], line_cb: Any) -> None:
        nonlocal last_activity
        if stream is None:
            return
        pending = bytearray()
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                with lock:
                    target.append(chunk)
                    last_activity = time.monotonic()
                if line_cb is not None:
                    for fragment in chunk.splitlines(keepends=True):
                        pending.extend(fragment)
                        if fragment.endswith(b"\n"):
                            _emit_line(line_cb, pending)
                            pending.clear()
            if line_cb is not None and pending:
                _emit_line(line_cb, pending)
        except OSError:
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    t_out = threading.Thread(target=_pump, args=(proc.stdout, out_chunks, on_stdout_line), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc.stderr, err_chunks, on_stderr_line), daemon=True)
    t_in = threading.Thread(target=_feed_stdin, daemon=True)
    t_out.start()
    t_err.start()
    t_in.start()

    timeout_reason: str | None = None
    while proc.poll() is None:
        now = time.monotonic()
        with lock:
            idle_elapsed = now - last_activity
        total_elapsed = now - started
        if cancel_event is not None and cancel_event.is_set():
            timeout_reason = "cancelled"
            _kill_process_tree(proc)
            break
        if timeout_sec > 0 and total_elapsed >= timeout_sec:
            timeout_reason = "total"
            _kill_process_tree(proc)
            break
        if idle_timeout_sec > 0 and idle_elapsed >= idle_timeout_sec:
            timeout_reason = "idle"
            _kill_process_tree(proc)
            break
        if cancel_event is None:
            time.sleep(0.05)
        else:
            cancel_event.wait(0.05)

    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        proc.wait(timeout=2.0)
    t_in.join(timeout=1.5)
    t_out.join(timeout=1.5)
    t_err.join(timeout=1.5)

    exit_code = -1 if timeout_reason else int(proc.returncode if proc.returncode is not None else 1)
    raw_stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
    raw_stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
    return exit_code, raw_stdout, raw_stderr, timeout_reason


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
        "cache_write_tokens": 0,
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
                    usage["cache_write_tokens"] += int(
                        step_usage.get("cacheWriteTokens")
                        or step_usage.get("cache_creation_input_tokens")
                        or 0
                    )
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

    usage["effective_tokens"] = usage["input_tokens"] + usage["output_tokens"]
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
    ensure_log_dir(log_dir)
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
    timeout: int = 600,
    idle_timeout: int = 180,
    max_chars: int = 2500,
    env_file_path: Path | None = None,
    api_key_env: str = "DEEPSEEK_API_KEY",
    task_name: str | None = None,
    role: str | None = None,
    on_session_id: Any = None,
    on_progress: Any = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Execute dsh headless via UTF-8 stdin, stream JSONL logs live, and return summary dict."""
    dsh_bin = resolve_dsh_binary(env)
    if not dsh_bin:
        err_msg = "未找到 dsh 可执行文件，请检查 DeepSeek Harness 安装或设置 DSH_BIN。"
        return {
            "status": "error",
            "exit_code": 2,
            "error_code": "DSH_NOT_FOUND",
            "error_message": err_msg,
            "recovery_scope": "session",
            "primary_agent_tip": build_primary_agent_tip("DSH_NOT_FOUND", err_msg),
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

    ensure_log_dir(resolved_log_dir)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    log_file = resolved_log_dir / f"dsh_{stamp}_{os.getpid()}.jsonl"

    started = time.monotonic()
    timeout_reason: str | None = None
    exit_code = 1
    raw_stdout = ""
    raw_stderr = ""

    log_lock = threading.Lock()
    observed_sid: str | None = session_id
    sid_notified = False
    live_steps = 0
    live_eff_tokens = 0

    with log_file.open("w", encoding="utf-8") as log_fh:
        start_meta = {
            "type": "delegate_meta",
            "workdir": str(workdir),
            "profile": profile,
            "mode": mode,
            "task_name": task_name,
            "role": role,
            "session_id_arg": session_id,
            "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        log_fh.write(json.dumps(start_meta, ensure_ascii=False) + "\n")
        log_fh.flush()

        def _handle_stdout_line(line: str) -> None:
            nonlocal observed_sid, sid_notified, live_steps, live_eff_tokens
            with log_lock:
                log_fh.write(line + "\n")
                log_fh.flush()
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                return
            if not isinstance(evt, dict):
                return

            evt_sid = evt.get("sessionId") or evt.get("session_id")
            if isinstance(evt_sid, str) and evt_sid and (not sid_notified or evt_sid != observed_sid):
                observed_sid = evt_sid
                sid_notified = True
                if on_session_id is not None:
                    try:
                        on_session_id(evt_sid, str(log_file))
                    except Exception:  # noqa: BLE001
                        pass

            if evt.get("type") == "status" and evt.get("phase") == "step_end":
                live_steps += 1
                su = evt.get("usage")
                if isinstance(su, dict):
                    live_eff_tokens += int(su.get("inputTokens") or 0) + int(su.get("outputTokens") or 0)
                if on_progress is not None:
                    try:
                        on_progress(live_steps, round(time.monotonic() - started, 1), live_eff_tokens)
                    except Exception:  # noqa: BLE001
                        pass

        try:
            exit_code, raw_stdout, raw_stderr, timeout_reason = run_process_with_idle_timeout(
                cmd,
                input_bytes=prompt.encode("utf-8"),
                cwd=workdir,
                env=env,
                timeout_sec=timeout,
                idle_timeout_sec=idle_timeout,
                on_stdout_line=_handle_stdout_line,
                cancel_event=cancel_event,
            )
        except OSError as exc:
            raw_stderr = str(exc)

        timed_out = timeout_reason in ("idle", "total")
        duration_sec = round(time.monotonic() - started, 2)
        if raw_stderr.strip():
            log_fh.write(json.dumps({"type": "delegate_stderr", "text": raw_stderr}, ensure_ascii=False) + "\n")
        end_meta = {
            "type": "delegate_end",
            "exit_code": exit_code,
            "timed_out": timed_out,
            "timeout_reason": timeout_reason,
            "duration_sec": duration_sec,
            "session_id": observed_sid,
        }
        log_fh.write(json.dumps(end_meta, ensure_ascii=False) + "\n")
        log_fh.flush()

    parsed = parse_ndjson_events(raw_stdout)
    error_code = parsed["error_code"]
    error_message = parsed["error_message"]
    limit_type: str | None = None

    if timeout_reason == "cancelled":
        status = "cancelled"
        error_code = "SUBAGENT_CANCELLED"
        error_message = "子代理执行被中断信号取消（已保留实时日志与已消耗统计）"
    elif timeout_reason == "idle":
        status = "timeout"
        error_code = "SUBAGENT_IDLE_TIMEOUT"
        limit_type = "idle_timeout_sec"
        error_message = f"子代理连续 {idle_timeout}s 未输出新内容（空闲超时熔断）"
    elif timeout_reason == "total":
        status = "timeout"
        error_code = "SUBAGENT_TIMEOUT"
        limit_type = "max_call_duration_sec"
        error_message = f"dsh 执行超过单次时长上限（>{timeout}s）"
    elif exit_code == 0 and not error_code:
        status = "ok"
    else:
        status = "error"

    if error_code == "MISSING_CREDENTIAL":
        key_name = (api_key_env or "DEEPSEEK_API_KEY").strip() or "DEEPSEEK_API_KEY"
        env_hint = f"（推荐写入: {env_file_path}）" if env_file_path else ""
        error_message = (
            (error_message or "")
            + f" [提示: 请设置 {key_name} 环境变量或在 .env 文件中填写{env_hint}]"
        )

    result: dict[str, Any] = {
        "status": status,
        "exit_code": exit_code,
        "session_id": parsed["session_id"] or observed_sid or session_id,
        "duration_sec": duration_sec,
        "steps": parsed["steps"],
        "usage": parsed["usage"],
        "final_message": truncate_text(parsed["final_text"], max_chars, log_file),
        "full_final_message": parsed["final_text"],
        "log_file": str(log_file),
    }
    if error_code:
        result["error_code"] = error_code
    if error_message:
        result["error_message"] = error_message
    if limit_type:
        result["limit_type"] = limit_type
    if status != "ok":
        result["recovery_scope"] = get_recovery_scope(error_code or "SUBAGENT_ERROR", limit_type)
        result["primary_agent_tip"] = build_primary_agent_tip(
            error_code or "SUBAGENT_ERROR",
            error_message or "",
            limit_type=limit_type,
        )
    if status != "ok" and raw_stderr.strip():
        stderr_lines = [ln for ln in raw_stderr.strip().splitlines() if ln.strip()]
        result["stderr_tail"] = "\n".join(stderr_lines[-5:])

    return result
