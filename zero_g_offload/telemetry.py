"""Global JSONL telemetry ledger with 5-dimension aggregation and cost核算."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .config import resolve_telemetry_file
from .io_utils import file_lock
from .pricing import DEFAULT_USD_TO_CNY, calculate_cost, load_pricing


@dataclass(frozen=True)
class _LedgerSnapshot:
    stat: os.stat_result
    header: bytes
    digest: bytes
    records: list[dict[str, Any]]


@dataclass(frozen=True)
class _SummaryCache:
    records: list[dict[str, Any]]
    day: str
    period: str
    pricing: dict[str, Any]
    recent_limit: int
    summary: dict[str, Any]


_CACHE_LOCK = threading.RLock()
_RECORDS_CACHE: dict[Path, _LedgerSnapshot] = {}
_SUMMARY_CACHE: _SummaryCache | None = None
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


def _usage_snapshot(telemetry_file: Path | str | None) -> list[dict[str, Any]]:
    """Share a read-only snapshot internally. Appends publish a new list for cache invalidation."""
    target = resolve_telemetry_file(telemetry_file)
    with _CACHE_LOCK:
        cached = _RECORDS_CACHE.get(target)
    try:
        with target.open("rb") as fh:
            st = os.fstat(fh.fileno())
            header = fh.read(min(st.st_size, _HEADER_BYTES))
            if (
                cached
                and st.st_ino == cached.stat.st_ino
                and st.st_size == cached.stat.st_size
                and st.st_mtime_ns == cached.stat.st_mtime_ns
                and st.st_ctime_ns == cached.stat.st_ctime_ns
                and header == cached.header
            ):
                return cached.records

            # A larger file with the same header may be an in-place rewrite.
            # Verify the old bytes in bounded chunks before reusing parsed records.
            fh.seek(0)
            digest = hashlib.sha256()
            offset = 0
            records: list[dict[str, Any]] = []
            if cached and st.st_size > cached.stat.st_size and header.startswith(cached.header):
                remaining = cached.stat.st_size
                while remaining:
                    chunk = fh.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        break
                    digest.update(chunk)
                    remaining -= len(chunk)
                if not remaining and digest.digest() == cached.digest:
                    offset = cached.stat.st_size
                    records = list(cached.records)
                else:
                    fh.seek(0)
                    digest = hashlib.sha256()
            block = fh.read(st.st_size - offset)
    except OSError:
        with _CACHE_LOCK:
            _RECORDS_CACHE.pop(target, None)
        return []

    for raw_line in block.decode("utf-8", errors="replace").splitlines():
        parsed = _parse_telemetry_line(raw_line)
        if parsed is not None:
            records.append(parsed)
    # Re-read an unfinished JSONL tail on the next poll, even if it split a UTF-8 character.
    if offset + len(block) == st.st_size and (not block or block.endswith(b"\n")):
        digest.update(block)
        with _CACHE_LOCK:
            if _RECORDS_CACHE.get(target) is cached:
                _RECORDS_CACHE[target] = _LedgerSnapshot(st, header, digest.digest(), records)
    return records


def load_usage_records(telemetry_file: Path | str | None = None) -> list[dict[str, Any]]:
    """Return independent records to callers that may edit them."""
    return [{**rec, "usage": dict(rec["usage"])} for rec in _usage_snapshot(telemetry_file)]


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


def _record_date(rec: dict[str, Any]) -> str:
    return str(rec.get("date") or str(rec.get("timestamp", ""))[:10])


def _record_pricing(rec: dict[str, Any], cfg: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    model = str(rec.get("model") or "deepseek-flash")
    pid = str(rec.get("provider_id") or "deepseek-harness")
    pid_lower = pid.strip().lower()
    local = bool(rec.get("is_local_free")) or pid_lower == "ollama" or pid_lower.startswith("ollama-")
    cost = calculate_cost(rec["usage"], model=model, pricing_cfg=cfg, is_local_free=local)
    return pid, model, cost


def load_today_usage(
    telemetry_file: Path | str | None = None,
    *,
    pricing_cfg: dict[str, Any] | None = None,
    today: str | None = None,
) -> dict[str, Any]:
    """Compute the quota bucket without pricing older calls or constructing dashboard views."""
    cfg = pricing_cfg or load_pricing()
    day = today or date.today().isoformat()
    bucket = _new_bucket({"date": day})
    for rec in _usage_snapshot(telemetry_file):
        if _record_date(rec) == day:
            _, _, cost_info = _record_pricing(rec, cfg)
            _accumulate(bucket, rec, cost_info)
    return _finalize_bucket_metrics(bucket)


def _copy_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """Aggregate buckets contain scalars. Only the recent calls have nested usage and costs."""
    result = {}
    for key, value in summary.items():
        if key == "recent":
            result[key] = deepcopy(value)
        elif isinstance(value, list):
            result[key] = [bucket.copy() for bucket in value]
        elif isinstance(value, dict):
            result[key] = value.copy()
        else:
            result[key] = value
    return result


def _period_records(records: list[dict[str, Any]], period: str, day: str) -> list[dict[str, Any]]:
    """Restrict the source for all breakdowns, including conversations and providers."""
    if period == "all_time":
        return records
    if period == "today":
        return [rec for rec in records if _record_date(rec) == day]
    if period == "this_month":
        return [rec for rec in records if _record_date(rec)[:7] == day[:7]]
    if period == "this_week":
        current = date.fromisoformat(day)
        monday = current - timedelta(days=current.weekday())
        days = {(monday + timedelta(days=i)).isoformat() for i in range(7)}
        return [rec for rec in records if _record_date(rec) in days]
    raise ValueError(f"Invalid usage period: {period}")


def load_usage_summary(
    telemetry_file: Path | str | None = None,
    *,
    pricing_cfg: dict[str, Any] | None = None,
    today: str | None = None,
    recent_limit: int = 25,
    period: str = "all_time",
) -> dict[str, Any]:
    """Reuse the latest aggregation while the ledger, period, prices and detail level match."""
    global _SUMMARY_CACHE
    records = _usage_snapshot(telemetry_file)
    cfg = pricing_cfg or load_pricing()
    day = today or date.today().isoformat()
    with _CACHE_LOCK:
        cached = _SUMMARY_CACHE
    if (
        cached is not None
        and cached.records is records
        and cached.day == day
        and cached.period == period
        and cached.recent_limit == recent_limit
        and cached.pricing == cfg
    ):
        return _copy_summary(cached.summary)
    selected = _period_records(records, period, day)
    summary = summarize_usage(selected, pricing_cfg=cfg, today=day, recent_limit=recent_limit)
    entry = _SummaryCache(records, day, period, deepcopy(cfg), recent_limit, summary)
    with _CACHE_LOCK:
        _SUMMARY_CACHE = entry
    return _copy_summary(summary)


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

    recent: deque[tuple[dict[str, Any], dict[str, Any]]] = deque(maxlen=max(0, recent_limit))
    week_by_date: dict[str, str | None] = {}
    for rec in records:
        pid, model, cost_info = _record_pricing(rec, cfg)
        if recent_limit > 0:
            recent.append((rec, cost_info))

        _accumulate(all_time_bucket, rec, cost_info)

        rec_date_str = _record_date(rec)
        if rec_date_str not in week_by_date:
            try:
                week_by_date[rec_date_str] = _iso_week_key(datetime.strptime(rec_date_str, "%Y-%m-%d").date())
            except ValueError:
                week_by_date[rec_date_str] = None
        rec_week = week_by_date[rec_date_str]

        if rec_date_str == today_str:
            _accumulate(today_bucket, rec, cost_info)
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
        if cid not in by_conv_map:
            by_conv_map[cid] = _new_bucket(
                {"conversation_id": cid, "conversation_label": clabel, "last_used_at": ""}
            )
        conv_bucket = by_conv_map[cid]
        _accumulate(conv_bucket, rec, cost_info)
        ts = str(rec.get("timestamp") or "")
        if ts > conv_bucket["last_used_at"]:
            conv_bucket["last_used_at"] = ts
            conv_bucket["conversation_label"] = clabel

        prov_key = f"{pid}::{model}"
        if prov_key not in by_provider_map:
            by_provider_map[prov_key] = _new_bucket({"provider_id": pid, "model": model})
        _accumulate(by_provider_map[prov_key], rec, cost_info)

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
        for rec, cost_info in reversed(recent):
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
