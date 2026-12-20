"""Global JSONL telemetry ledger with 5-dimension aggregation and cost核算."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .config import resolve_telemetry_file
from .io_utils import file_lock
from .pricing import DEFAULT_USD_TO_CNY, calculate_cost, load_pricing

_CACHE_LOCK = threading.RLock()
_RECORDS_CACHE: dict[Path, tuple[int, int, int, bytes, int, list[dict[str, Any]]]] = {}
_DIR_MARKER_CACHE: dict[Path, tuple[float, tuple[str, str] | None]] = {}
_DIR_MARKER_TTL_SEC = 10.0
_HEADER_BYTES = 128


def _empty_usage() -> dict[str, int]:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "effective_tokens": 0,
        "total_tokens": 0,
    }


def _normalize_usage(raw: Any) -> dict[str, int]:
    usage = _empty_usage()
    if not isinstance(raw, dict):
        return usage
    mapping = {
        "input_tokens": ("input_tokens", "inputTokens", "prompt_tokens"),
        "output_tokens": ("output_tokens", "outputTokens", "completion_tokens"),
        "cache_read_tokens": ("cache_read_tokens", "cacheReadTokens", "cache_read_input_tokens"),
        "cache_write_tokens": ("cache_write_tokens", "cacheWriteTokens", "cache_creation_input_tokens"),
        "total_tokens": ("total_tokens", "totalTokens"),
    }
    for norm_key, candidates in mapping.items():
        for cand in candidates:
            if cand in raw and raw[cand] is not None:
                try:
                    usage[norm_key] = max(0, int(raw[cand]))
                except (TypeError, ValueError):
                    usage[norm_key] = 0
                break
    usage["effective_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    if usage["total_tokens"] == 0:
        usage["total_tokens"] = (
            usage["effective_tokens"]
            + usage["cache_read_tokens"]
            + usage["cache_write_tokens"]
        )
    return usage


def _read_dir_marker(parent: Path) -> tuple[str, str] | None:
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _DIR_MARKER_CACHE.get(parent)
        if cached is not None and (now - cached[0]) < _DIR_MARKER_TTL_SEC:
            return cached[1]
    result: tuple[str, str] | None = None
    marker = parent / ".conversation.json"
    if marker.is_file():
        try:
            meta = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = None
        if isinstance(meta, dict):
            cid = str(meta.get("conversation_id") or "").strip()
            folder = str(meta.get("folder_name") or "").strip()
            title = str(meta.get("current_title") or "").strip()
            label = f"{folder} · {title}" if (folder and title) else (folder or title or cid)
            if cid:
                result = (cid, label)
    with _CACHE_LOCK:
        _DIR_MARKER_CACHE[parent] = (now, result)
    return result


def _discover_conversation_markers(roots: list[Path]) -> list[tuple[str, str]]:
    """Collect (conversation_id, friendly_label) pairs by walking ancestor dirs for .conversation.json."""
    found: list[tuple[str, str]] = []
    seen_dirs: set[Path] = set()
    for base in roots:
        try:
            resolved = base.resolve()
        except OSError:
            continue
        for parent in [resolved, *list(resolved.parents)[:5]]:
            if parent in seen_dirs:
                continue
            seen_dirs.add(parent)
            hit = _read_dir_marker(parent)
            if hit is not None:
                found.append(hit)
    return found


def detect_conversation_meta(
    workdir: Path,
    explicit_id: str | None = None,
    extra_search_dirs: list[Path] | None = None,
) -> tuple[str, str]:
    """Identify conversation_id and human-friendly label from args, env, or .conversation.json."""
    search_roots: list[Path] = [workdir]
    for extra in extra_search_dirs or []:
        if extra:
            search_roots.append(extra)
    markers = _discover_conversation_markers(search_roots)

    if explicit_id and explicit_id.strip():
        eid = explicit_id.strip()
        for cid, label in markers:
            if cid == eid and label:
                return eid, label
        return eid, eid

    if markers:
        return markers[0]

    env_cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    if env_cid:
        return env_cid, env_cid

    try:
        resolved = workdir.resolve()
        fallback_name = resolved.name or str(resolved)
    except OSError:
        fallback_name = str(workdir)
    return f"workdir:{fallback_name}", fallback_name


def append_usage_record(
    record: dict[str, Any],
    telemetry_file: Path | str | None = None,
) -> Path:
    """Append a single invocation record to the global JSONL telemetry ledger."""
    target = resolve_telemetry_file(telemetry_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    entry = dict(record)
    entry.setdefault("timestamp", now.isoformat(timespec="seconds"))
    if "date" not in entry or not entry["date"]:
        entry["date"] = str(entry["timestamp"])[:10]
    entry.setdefault("provider_id", "deepseek-harness")
    entry.setdefault("model", "deepseek-flash")
    entry.setdefault("conversation_id", "default")
    entry.setdefault("conversation_label", entry["conversation_id"])
    entry["usage"] = _normalize_usage(entry.get("usage"))
    with file_lock(target):
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return target


def _parse_telemetry_line(line: str) -> dict[str, Any] | None:
    stripped = line.strip()
    if not stripped:
        return None
    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    obj["usage"] = _normalize_usage(obj.get("usage"))
    if not obj.get("model"):
        obj["model"] = "deepseek-flash"
    if not obj.get("provider_id"):
        obj["provider_id"] = "deepseek-harness"
    if not obj.get("conversation_id"):
        workdir_str = str(obj.get("workdir") or "")
        log_str = str(obj.get("log_file") or "")
        extra_dirs = [Path(log_str).parent] if log_str else []
        if workdir_str or extra_dirs:
            cid, clabel = detect_conversation_meta(
                Path(workdir_str or "."),
                extra_search_dirs=extra_dirs,
            )
            obj["conversation_id"] = cid
            obj["conversation_label"] = clabel
        else:
            obj["conversation_id"] = "default"
            obj["conversation_label"] = "默认对话"
    elif obj.get("log_file") and (
        not obj.get("conversation_label")
        or obj.get("conversation_label") == obj.get("conversation_id")
    ):
        _cid, clabel = detect_conversation_meta(
            Path(str(obj.get("workdir") or ".")),
            explicit_id=str(obj.get("conversation_id") or ""),
            extra_search_dirs=[Path(str(obj["log_file"])).parent],
        )
        if clabel and clabel != obj.get("conversation_id"):
            obj["conversation_label"] = clabel
    return obj


def _clone_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**rec, "usage": dict(rec["usage"])} for rec in records]


def load_usage_records(telemetry_file: Path | str | None = None) -> list[dict[str, Any]]:
    """Read all valid records from the global JSONL telemetry ledger with incremental caching."""
    target = resolve_telemetry_file(telemetry_file)
    if not target.is_file():
        with _CACHE_LOCK:
            _RECORDS_CACHE.pop(target, None)
        return []
    try:
        st = target.stat()
    except OSError:
        return []

    mtime_ns = st.st_mtime_ns
    ctime_ns = st.st_ctime_ns
    size = st.st_size
    try:
        with target.open("rb") as fh:
            header = fh.read(_HEADER_BYTES)
    except OSError:
        return []

    tail_to_parse: tuple[bytes, int, list[dict[str, Any]]] | None = None
    with _CACHE_LOCK:
        cached = _RECORDS_CACHE.get(target)
        if cached is not None:
            c_mtime, c_ctime, c_size, c_header, c_offset, c_records = cached
            if c_mtime == mtime_ns and c_ctime == ctime_ns and c_size == size and c_header == header:
                return _clone_records(c_records)
            if size > c_size and c_header and header.startswith(c_header):
                try:
                    with target.open("rb") as fh:
                        fh.seek(c_offset)
                        tail_bytes = fh.read()
                        new_offset = c_offset + len(tail_bytes)
                    tail_to_parse = (tail_bytes, new_offset, list(c_records))
                except OSError:
                    tail_to_parse = None

    if tail_to_parse is not None:
        tail_bytes, new_offset, new_records = tail_to_parse
        for raw_line in tail_bytes.decode("utf-8", errors="replace").splitlines():
            parsed = _parse_telemetry_line(raw_line)
            if parsed is not None:
                new_records.append(parsed)
        with _CACHE_LOCK:
            _RECORDS_CACHE[target] = (mtime_ns, ctime_ns, size, header, new_offset, new_records)
        return _clone_records(new_records)

    try:
        full_bytes = target.read_bytes()
    except OSError:
        return []
    records: list[dict[str, Any]] = []
    for raw_line in full_bytes.decode("utf-8", errors="replace").splitlines():
        parsed = _parse_telemetry_line(raw_line)
        if parsed is not None:
            records.append(parsed)
    with _CACHE_LOCK:
        _RECORDS_CACHE[target] = (mtime_ns, ctime_ns, size, header, len(full_bytes), records)
    return _clone_records(records)


def _new_bucket(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    base: dict[str, Any] = {
        "calls": 0,
        "ok_calls": 0,
        "error_calls": 0,
        "steps": 0,
        "duration_sec": 0.0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "effective_tokens": 0,
        "total_tokens": 0,
        "estimated_saved_main_output_tokens": 0,
        "cost_cny": 0.0,
        "cost_usd": 0.0,
    }
    if extra:
        base.update(extra)
    return base


def _accumulate(bucket: dict[str, Any], rec: dict[str, Any], cost_info: dict[str, Any]) -> None:
    bucket["calls"] += 1
    if rec.get("status") == "ok":
        bucket["ok_calls"] += 1
    else:
        bucket["error_calls"] += 1
    bucket["steps"] += int(rec.get("steps") or 0)
    bucket["duration_sec"] = round(bucket["duration_sec"] + max(0.0, float(rec.get("duration_sec") or 0.0)), 3)
    usage = rec["usage"]
    bucket["input_tokens"] += usage["input_tokens"]
    bucket["output_tokens"] += usage["output_tokens"]
    bucket["cache_read_tokens"] += usage["cache_read_tokens"]
    bucket["cache_write_tokens"] += usage["cache_write_tokens"]
    bucket["effective_tokens"] += usage["input_tokens"] + usage["output_tokens"]
    bucket["total_tokens"] += usage["total_tokens"]
    if rec.get("status") == "ok":
        bucket["estimated_saved_main_output_tokens"] += int(round(usage["output_tokens"] * 0.85))
    bucket["cost_cny"] = round(bucket["cost_cny"] + float(cost_info["total_cost_cny"]), 6)
    bucket["cost_usd"] = round(bucket["cost_usd"] + float(cost_info["total_cost_usd"]), 6)


def _finalize_bucket_metrics(bucket: dict[str, Any]) -> dict[str, Any]:
    calls = int(bucket.get("calls") or 0)
    ok_calls = int(bucket.get("ok_calls") or 0)
    inp = int(bucket.get("input_tokens") or 0)
    cr = int(bucket.get("cache_read_tokens") or 0)
    dur = float(bucket.get("duration_sec") or 0.0)
    bucket["cache_hit_rate_pct"] = round((cr / (inp + cr)) * 100.0, 1) if (inp + cr) > 0 else 0.0
    bucket["success_rate_pct"] = round((ok_calls / calls) * 100.0, 1) if calls > 0 else 0.0
    bucket["avg_duration_sec"] = round(dur / calls, 2) if calls > 0 else 0.0
    return bucket


def _iso_week_key(dt: date) -> str:
    iso = dt.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _month_keys(today_dt: date, count: int = 12) -> list[str]:
    keys: list[str] = []
    year, month = today_dt.year, today_dt.month
    for _ in range(count):
        keys.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    keys.reverse()
    return keys


def _week_keys(today_dt: date, count: int = 8) -> list[str]:
    keys: list[str] = []
    for offset in range(count - 1, -1, -1):
        keys.append(_iso_week_key(today_dt - timedelta(weeks=offset)))
    return keys


def summarize_usage(
    records: list[dict[str, Any]],
    *,
    pricing_cfg: dict[str, Any] | None = None,
    today: str | None = None,
    recent_limit: int = 25,
) -> dict[str, Any]:
    """Aggregate usage and costs by conversation, day, week, month, provider, and all-time."""
    cfg = pricing_cfg or load_pricing()
    now_local = datetime.now().astimezone()
    today_str = today or now_local.strftime("%Y-%m-%d")
    today_dt = datetime.strptime(today_str, "%Y-%m-%d").date()
    this_week_key = _iso_week_key(today_dt)
    this_month_key = today_str[:7]

    this_monday = today_dt - timedelta(days=today_dt.weekday())
    calendar_start = this_monday - timedelta(weeks=11)
    day_dates = [calendar_start + timedelta(days=offset) for offset in range(84)]
    day_keys = [dt.isoformat() for dt in day_dates]
    week_ranges: list[tuple[str, str, str]] = []
    for offset in range(7, -1, -1):
        wk_mon = this_monday - timedelta(weeks=offset)
        wk_sun = wk_mon + timedelta(days=6)
        week_ranges.append((_iso_week_key(wk_mon), wk_mon.isoformat(), wk_sun.isoformat()))
    week_keys = [w[0] for w in week_ranges]
    month_keys = _month_keys(today_dt, 12)

    today_bucket = _new_bucket({"date": today_str})
    week_bucket = _new_bucket({"week": this_week_key})
    month_bucket = _new_bucket({"month": this_month_key})
    all_time_bucket = _new_bucket()

    by_day_map = {
        dt.isoformat(): _new_bucket(
            {
                "label": dt.isoformat(),
                "date": dt.isoformat(),
                "weekday": dt.weekday(),
                "future": dt > today_dt,
            }
        )
        for dt in day_dates
    }
    by_week_map = {
        wk: _new_bucket({"label": wk, "week": wk, "start_date": sd, "end_date": ed})
        for wk, sd, ed in week_ranges
    }
    by_month_map = {k: _new_bucket({"label": k, "month": k}) for k in month_keys}
    by_conv_map: dict[str, dict[str, Any]] = {}
    by_provider_map: dict[str, dict[str, Any]] = {}

    enriched_records: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for rec in records:
        model = str(rec.get("model") or "deepseek-flash")
        pid = str(rec.get("provider_id") or "deepseek-harness")
        pid_lower = pid.strip().lower()
        rec_local_free = bool(rec.get("is_local_free")) or pid_lower == "ollama" or pid_lower.startswith("ollama-")
        cost_info = calculate_cost(
            rec["usage"],
            model=model,
            pricing_cfg=cfg,
            is_local_free=rec_local_free,
        )
        enriched_records.append((rec, cost_info))

        _accumulate(all_time_bucket, rec, cost_info)

        rec_date_str = str(rec.get("date") or str(rec.get("timestamp", ""))[:10])
        try:
            rec_dt = datetime.strptime(rec_date_str, "%Y-%m-%d").date()
        except ValueError:
            rec_dt = None

        if rec_date_str == today_str:
            _accumulate(today_bucket, rec, cost_info)
        if rec_dt is not None:
            rec_week = _iso_week_key(rec_dt)
            if rec_week == this_week_key:
                _accumulate(week_bucket, rec, cost_info)
            if rec_week in by_week_map:
                _accumulate(by_week_map[rec_week], rec, cost_info)

        rec_month = rec_date_str[:7]
        if rec_month == this_month_key:
            _accumulate(month_bucket, rec, cost_info)
        if rec_date_str in by_day_map:
            _accumulate(by_day_map[rec_date_str], rec, cost_info)
        if rec_month in by_month_map:
            _accumulate(by_month_map[rec_month], rec, cost_info)

        cid = str(rec.get("conversation_id") or "default")
        clabel = str(rec.get("conversation_label") or cid)
        conv_bucket = by_conv_map.setdefault(
            cid,
            _new_bucket(
                {
                    "conversation_id": cid,
                    "conversation_label": clabel,
                    "last_used_at": "",
                }
            ),
        )
        _accumulate(conv_bucket, rec, cost_info)
        ts = str(rec.get("timestamp") or "")
        if ts > conv_bucket["last_used_at"]:
            conv_bucket["last_used_at"] = ts
            conv_bucket["conversation_label"] = clabel

        pid = str(rec.get("provider_id") or "deepseek-harness")
        prov_key = f"{pid}::{model}"
        prov_bucket = by_provider_map.setdefault(
            prov_key,
            _new_bucket({"provider_id": pid, "model": model}),
        )
        _accumulate(prov_bucket, rec, cost_info)

    by_conversation = []
    for item in by_conv_map.values():
        calls = max(1, item["calls"])
        item["avg_cost_cny"] = round(item["cost_cny"] / calls, 6)
        item["avg_cost_usd"] = round(item["cost_usd"] / calls, 6)
        _finalize_bucket_metrics(item)
        by_conversation.append(item)
    by_conversation.sort(key=lambda x: x["last_used_at"], reverse=True)

    by_provider = sorted(
        (_finalize_bucket_metrics(item) for item in by_provider_map.values()),
        key=lambda x: x["cost_cny"],
        reverse=True,
    )

    _finalize_bucket_metrics(today_bucket)
    _finalize_bucket_metrics(week_bucket)
    _finalize_bucket_metrics(month_bucket)
    _finalize_bucket_metrics(all_time_bucket)
    by_day_list = [_finalize_bucket_metrics(by_day_map[k]) for k in day_keys]
    by_week_list = [_finalize_bucket_metrics(by_week_map[k]) for k in week_keys]
    by_month_list = [_finalize_bucket_metrics(by_month_map[k]) for k in month_keys]

    recent_items: list[dict[str, Any]] = []
    if recent_limit > 0:
        for rec, cost_info in reversed(enriched_records[-recent_limit:]):
            log_file_str = str(rec.get("log_file") or "")
            log_uri_str = ""
            if log_file_str:
                try:
                    log_path = Path(log_file_str).resolve()
                    if log_path.suffix == ".jsonl":
                        log_uri_str = log_path.as_uri()
                except (OSError, ValueError):
                    log_uri_str = ""
            recent_items.append(
                {
                    "timestamp": rec.get("timestamp", ""),
                    "date": rec.get("date", ""),
                    "conversation_id": rec.get("conversation_id", "default"),
                    "conversation_label": rec.get("conversation_label", "默认对话"),
                    "task_name": rec.get("task_name") or "-",
                    "provider_id": rec.get("provider_id") or "deepseek-harness",
                    "model": rec.get("model") or "deepseek-flash",
                    "role": rec.get("role") or "coder",
                    "mode": rec.get("mode") or "workspace-write",
                    "status": rec.get("status") or "unknown",
                    "error_code": str(rec.get("error_code") or ""),
                    "failover_from": str(rec.get("failover_from") or ""),
                    "steps": int(rec.get("steps") or 0),
                    "duration_sec": float(rec.get("duration_sec") or 0.0),
                    "session_id": rec.get("session_id"),
                    "workdir": rec.get("workdir", ""),
                    "usage": rec["usage"],
                    "cost": cost_info,
                    "log_file": log_file_str,
                    "log_uri": log_uri_str,
                }
            )

    return {
        "display_currency": cfg.get("display_currency", "CNY"),
        "usd_to_cny": cfg.get("usd_to_cny", DEFAULT_USD_TO_CNY),
        "today": today_bucket,
        "this_week": week_bucket,
        "this_month": month_bucket,
        "all_time": all_time_bucket,
        "by_conversation": by_conversation,
        "by_day": by_day_list,
        "by_week": by_week_list,
        "by_month": by_month_list,
        "by_provider": by_provider,
        "recent": recent_items,
    }


def import_from_dsh_logs(
    logs_dir: Path,
    telemetry_file: Path | str | None = None,
) -> int:
    """One-time helper to import historical .jsonl logs into the global ledger without duplicates."""
    if not logs_dir.is_dir():
        return 0

    existing = load_usage_records(telemetry_file)
    seen_logs = {str(item.get("log_file", "")) for item in existing if item.get("log_file")}
    imported = 0

    for log_path in sorted(logs_dir.glob("*.jsonl")):
        resolved_log = str(log_path.resolve())
        if resolved_log in seen_logs:
            continue

        meta: dict[str, Any] = {}
        end_meta: dict[str, Any] = {}
        session_id: str | None = None
        steps = 0
        usage = _empty_usage()
        summary_usage = _empty_usage()
        has_step_usage = False
        has_summary_usage = False
        status = "ok"
        has_final = False

        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                evt = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if not isinstance(evt, dict):
                continue

            evt_type = evt.get("type")
            if evt_type == "delegate_meta":
                meta = evt
                continue
            if evt_type == "http_response":
                body = evt.get("body")
                if isinstance(body, dict) and isinstance(body.get("usage"), dict):
                    raw_u = body["usage"]
                    prompt_tok = max(0, int(raw_u.get("prompt_tokens") or raw_u.get("input_tokens") or 0))
                    out_tok = max(0, int(raw_u.get("completion_tokens") or raw_u.get("output_tokens") or 0))
                    details = raw_u.get("prompt_tokens_details")
                    cached = int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
                    if not cached:
                        cached = int(raw_u.get("prompt_cache_hit_tokens") or 0)
                    cached = max(0, cached)
                    uncached = max(0, prompt_tok - cached) if cached <= prompt_tok else prompt_tok
                    total_tok = max(0, int(raw_u.get("total_tokens") or (prompt_tok + out_tok)))
                    has_summary_usage = True
                    summary_usage = _normalize_usage(
                        {
                            "input_tokens": uncached,
                            "output_tokens": out_tok,
                            "cache_read_tokens": cached,
                            "cache_write_tokens": 0,
                            "total_tokens": total_tok,
                        }
                    )
                continue
            if evt_type == "delegate_end":
                end_meta = evt
                session_id = evt.get("session_id") or session_id
                continue
            if evt_type == "session":
                session_id = evt.get("sessionId") or evt.get("session_id") or session_id
            elif evt_type == "status" and evt.get("phase") == "step_end":
                steps += 1
                raw_u = evt.get("usage")
                if isinstance(raw_u, dict):
                    has_step_usage = True
                    step_usage = _normalize_usage(raw_u)
                    for k in usage:
                        usage[k] += step_usage[k]
                continue
            elif evt_type == "final":
                has_final = True
                session_id = evt.get("sessionId") or evt.get("session_id") or session_id
                reason = evt.get("reason")
                if isinstance(reason, dict) and reason.get("kind") == "error":
                    status = "error"

            sid = evt.get("sessionId") or evt.get("session_id")
            if isinstance(sid, str) and sid:
                session_id = sid
            raw_obj_usage = evt.get("usage")
            if isinstance(raw_obj_usage, dict):
                has_summary_usage = True
                summary_usage = _normalize_usage(raw_obj_usage)

        if not meta and not has_final and not end_meta:
            continue
        if not has_step_usage and has_summary_usage:
            usage = summary_usage
            steps = max(steps, 1)
        timeout_reason = end_meta.get("timeout_reason") or meta.get("timeout_reason")
        exit_code = end_meta.get("exit_code") if "exit_code" in end_meta else meta.get("exit_code")
        duration_sec = float(end_meta.get("duration_sec") or meta.get("duration_sec") or 0.0)
        if timeout_reason == "cancelled":
            status = "cancelled"
        elif timeout_reason in ("idle", "total"):
            status = "timeout"
        elif exit_code not in (None, 0):
            status = "error"

        ts = datetime.fromtimestamp(log_path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
        stamp_match = re.search(r"(\d{8})_(\d{6})", log_path.stem)
        if stamp_match:
            try:
                parsed_dt = datetime.strptime(f"{stamp_match.group(1)}{stamp_match.group(2)}", "%Y%m%d%H%M%S").astimezone()
                ts = parsed_dt.isoformat(timespec="seconds")
            except ValueError:
                pass

        workdir_str = str(meta.get("workdir") or "")
        cid, clabel = (
            detect_conversation_meta(Path(workdir_str or "."), extra_search_dirs=[logs_dir])
            if (workdir_str or logs_dir)
            else ("default", "默认对话")
        )

        adapter_meta = str(meta.get("adapter") or "").strip()
        default_pid = adapter_meta if adapter_meta and adapter_meta != "dsh" else "deepseek-harness"
        pid = str(meta.get("provider_id") or default_pid)
        model_name = str(meta.get("model") or "deepseek-flash")
        is_local_free = bool(meta.get("is_local_free")) or pid.strip().lower() == "ollama" or pid.strip().lower().startswith("ollama-")

        append_usage_record(
            {
                "timestamp": ts,
                "date": ts[:10],
                "conversation_id": cid,
                "conversation_label": clabel,
                "provider_id": pid,
                "model": model_name,
                "is_local_free": is_local_free,
                "session_id": session_id,
                "workdir": workdir_str,
                "task_name": meta.get("task_name") or "imported-log",
                "role": meta.get("role") or "coder",
                "mode": meta.get("mode") or "workspace-write",
                "status": status,
                "steps": steps,
                "duration_sec": duration_sec,
                "usage": usage,
                "log_file": resolved_log,
            },
            telemetry_file=telemetry_file,
        )
        seen_logs.add(resolved_log)
        imported += 1

    return imported
