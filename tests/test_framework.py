"""Comprehensive unit and integration tests for v3.0 universal subagent plugin."""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from acp_server.server import AcpDispatcher  # noqa: E402
from zero_g_offload import __version__  # noqa: E402
from zero_g_offload.adapters.base import ExecutionRequest  # noqa: E402
from zero_g_offload.adapters.cli_adapters import ClaudeCodeAdapter, CodexCliAdapter  # noqa: E402
from zero_g_offload.adapters.sandbox_tools import SandboxContext, execute_sandbox_tool  # noqa: E402
from zero_g_offload.cli import main as cli_main  # noqa: E402
from zero_g_offload.prompts import build_prompt  # noqa: E402
from zero_g_offload.state import TaskStateStore  # noqa: E402
from zero_g_offload.config import (  # noqa: E402
    apply_policy_preset,
    load_env_vars,
    load_policy,
    load_settings,
    parse_dotenv,
    resolve_dsh_binary,
    resolve_dsh_for_health,
    save_policy,
    save_settings,
    strip_jsonc_comments,
)
from zero_g_offload.debug_log import debug_log, sanitize_debug_data  # noqa: E402
from zero_g_offload.pricing import (  # noqa: E402
    DEFAULT_USD_TO_CNY,
    calculate_cost,
    ensure_fresh_exchange_rate,
    fetch_usd_to_cny_rate,
    load_pricing,
    match_model_price,
    save_pricing,
    sync_online_pricing,
)
from zero_g_offload.providers import (  # noqa: E402
    delete_provider,
    get_fallback_provider,
    get_provider,
    is_local_free_provider,
    load_providers,
    mask_secret,
    set_active_provider,
    set_env_secret,
    set_fallback_provider,
    set_role_provider,
    upsert_provider,
)
from zero_g_offload.runner import parse_ndjson_events, run_process_with_idle_timeout  # noqa: E402
from zero_g_offload.telemetry import (  # noqa: E402
    append_usage_record,
    detect_conversation_meta,
    load_today_usage,
    load_usage_records,
    load_usage_summary,
    summarize_usage,
)
from mcp_server.server import (  # noqa: E402
    APP_URI,
    app_apply_preset,
    app_delete_provider,
    app_get_dashboard_state,
    app_open_run_log,
    app_set_active_provider,
    app_set_display_currency,
    app_set_fallback_provider,
    app_set_role_provider,
    app_update_policy,
    app_update_pricing,
    app_update_settings,
    app_upsert_provider,
    dashboard_html,
    get_offload_status,
    get_usage_summary,
    open_dashboard,
)

MOCK_DSH_PY = r'''
import json
import os
import sys

args = sys.argv[1:]
_prompt = sys.stdin.read()
scenario = os.environ.get("MOCK_SCENARIO", "ok")
session_id = "session-mock-001"
if "--session-id" in args:
    session_id = args[args.index("--session-id") + 1]
if scenario == "hang_until_resume":
    scenario = "ok" if "--session-id" in args else "idle_hang"

if scenario == "ok":
    print(json.dumps({"type": "session", "sessionId": session_id, "cwd": os.getcwd()}))
    print(json.dumps({
        "type": "status",
        "phase": "step_end",
        "turn": 1,
        "step": 1,
        "usage": {"inputTokens": 1000, "outputTokens": 2000, "cacheReadTokens": 5000, "totalTokens": 8000},
    }))
    print(json.dumps({"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "done"}}))
    print(json.dumps({"type": "final", "sessionId": session_id, "reason": {"kind": "done"}, "text": "完成摘要：测试通过。"}))
    sys.exit(0)

if scenario == "long_output":
    print(json.dumps({"type": "session", "sessionId": session_id, "cwd": os.getcwd()}))
    print(json.dumps({"type": "status", "phase": "step_end", "turn": 1, "step": 1}))
    print(json.dumps({"type": "final", "sessionId": session_id, "reason": {"kind": "done"}, "text": "X" * 600}))
    sys.exit(0)

if scenario == "missing_credential":
    err = {
        "kind": "error",
        "error": {"message": "no API key", "code": "MISSING_CREDENTIAL"},
    }
    print(json.dumps({"type": "session", "sessionId": session_id, "cwd": os.getcwd()}))
    print(json.dumps({"type": "final", "sessionId": session_id, "reason": err, "text": ""}))
    print("dsh: MISSING_CREDENTIAL", file=sys.stderr)
    sys.exit(1)

if scenario == "idle_hang":
    import time
    print(json.dumps({"type": "session", "sessionId": session_id, "cwd": os.getcwd()}), flush=True)
    time.sleep(3.5)
    sys.exit(0)
'''


class _MockOpenAIHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _body = self.rfile.read(length)
        payload = {
            "id": "chatcmpl-mock-1",
            "choices": [{"message": {"role": "assistant", "content": "来自标准 OpenAI 兼容接口的回复"}}],
            "usage": {
                "prompt_tokens": 500,
                "completion_tokens": 200,
                "total_tokens": 700,
                "prompt_tokens_details": {"cached_tokens": 100},
            },
        }
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format, *args):  # noqa: A002, D401
        return


class TestUniversalPluginFramework(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.workdir = self.root / "work"
        self.workdir.mkdir()
        self.env_file = self.root / ".env"
        self.policy_file = self.root / "policy.json"
        self.telemetry_file = self.root / "usage_history.jsonl"
        self.providers_file = self.root / "providers.json"
        self.pricing_file = self.root / "pricing.json"
        self.settings_file = self.root / "settings.jsonc"
        self.debug_log_file = self.root / "debug.log"
        self.settings_file.write_text(
            (PLUGIN_ROOT / "config" / "settings.jsonc").read_text(encoding="utf-8"),
            encoding="utf-8",
        )

        self.policy_file.write_text(
            json.dumps(
                {
                    "enabled": True,
                    "delegation_mode": "auto",
                    "allow_auto_delegate": True,
                    "intensity": "balanced",
                    "context_load_threshold_pct": 60,
                    "min_lines_threshold": 80,
                    "min_files_threshold": 2,
                    "min_steps_threshold": 4,
                    "max_turns_per_task": 12,
                    "daily_token_limit": 30000000,
                    "daily_call_limit": 300,
                    "daily_cost_limit_cny": 50.0,
                    "max_call_duration_sec": 600,
                    "idle_timeout_sec": 180,
                    "permission_mode": "follow-primary",
                    "allowed_modes": ["read-only", "workspace-write", "danger-full-access"],
                }
            ),
            encoding="utf-8",
        )
        self.providers_file.write_text(
            (PLUGIN_ROOT / "config" / "providers.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        self.pricing_file.write_text(
            (PLUGIN_ROOT / "config" / "pricing.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )

        self.mock_py = self.root / "mock_dsh.py"
        self.mock_py.write_text(MOCK_DSH_PY, encoding="utf-8")

        if os.name == "nt":
            self.mock_bin = self.root / "mock_dsh.cmd"
            self.mock_bin.write_text(
                f'@echo off\r\n"{sys.executable}" "{self.mock_py}" %*\r\nexit /b %errorlevel%\r\n',
                encoding="utf-8",
            )
        else:
            self.mock_bin = self.root / "mock_dsh.sh"
            self.mock_bin.write_text(
                f'#!/usr/bin/env sh\n"{sys.executable}" "{self.mock_py}" "$@"\n',
                encoding="utf-8",
            )
            self.mock_bin.chmod(0o755)

        self.old_env = os.environ.copy()
        os.environ["DSH_BIN"] = str(self.mock_bin)
        os.environ.pop("DEEPSEEK_API_KEY", None)
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("ANTIGRAVITY_CONVERSATION_ID", None)
        os.environ["DSH_FRAMEWORK_ENV"] = str(self.env_file)
        os.environ["DSH_POLICY_FILE"] = str(self.policy_file)
        os.environ["DSH_TELEMETRY_FILE"] = str(self.telemetry_file)
        os.environ["DSH_PROVIDERS_FILE"] = str(self.providers_file)
        os.environ["DSH_PRICING_FILE"] = str(self.pricing_file)
        os.environ["DSH_SETTINGS_FILE"] = str(self.settings_file)
        os.environ["DSH_DEBUG_LOG_FILE"] = str(self.debug_log_file)
        os.environ["DSH_ACP_SESSIONS_FILE"] = str(self.root / "acp_sessions.json")
        os.environ["DSH_READONLY_LOGS_DIR"] = str(self.root / "readonly_logs")
        os.environ["DSH_OFFLINE_PRICING"] = "1"

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self.old_env)
        self.temp_dir.cleanup()

    def run_cli(self, argv: list[str]) -> tuple[int, dict]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(argv)
        return rc, json.loads(buf.getvalue().strip())

    def test_dashboard_reuses_dsh_detection_but_execution_resolves_fresh(self) -> None:
        os.environ.pop("DSH_BIN")
        os.environ["PATH"] = str(self.root)
        env, _, _ = load_env_vars()
        with (
            patch("zero_g_offload.config._DSH_HEALTH_CACHE", None),
            patch("zero_g_offload.config.shutil.which", return_value=str(self.mock_bin)) as which,
            patch("zero_g_offload.config.time") as clock,
        ):
            clock.monotonic.return_value = 10
            for _ in range(2):
                state = open_dashboard().structuredContent
                self.assertEqual(state["doctor"]["dsh_bin"], str(self.mock_bin))
                active = next(item for item in state["providers"] if item["active"])
                self.assertEqual(active["health"]["binary"], str(self.mock_bin))
            which.assert_called_once_with("dsh", path=str(self.root))

            # Launches must honor a new program even within the status polling interval.
            which.return_value = sys.executable
            self.assertEqual(resolve_dsh_binary(env), sys.executable)
            self.assertEqual(resolve_dsh_for_health({**env, "DSH_BIN": "explicit"}), "explicit")
            self.assertEqual(which.call_count, 2)
            clock.monotonic.return_value = 55
            self.assertEqual(resolve_dsh_for_health(env), str(self.mock_bin))
            self.assertEqual(which.call_count, 2)
            clock.monotonic.return_value = 71
            self.assertEqual(resolve_dsh_for_health(env), sys.executable)
            self.assertEqual(which.call_count, 3)

            new_env = {**env, "PATH": str(self.workdir), "LOCALAPPDATA": ""}
            which.return_value = str(self.mock_bin)
            self.assertEqual(resolve_dsh_for_health(new_env), str(self.mock_bin))
            self.mock_bin.unlink()
            which.return_value = None
            self.assertIsNone(resolve_dsh_for_health(new_env))
            which.return_value = sys.executable
            self.assertEqual(resolve_dsh_for_health(new_env), sys.executable)

    def test_pricing_single_and_dual_currency(self) -> None:
        cfg = load_pricing()
        rate = float(cfg["usd_to_cny"])
        # deepseek-flash: 0.30 USD/1M input, 0.006 USD/1M cache_read, 1.20 USD/1M output
        c_flash = calculate_cost(
            {"input_tokens": 100_000, "cache_read_tokens": 500_000, "output_tokens": 50_000},
            model="deepseek-flash",
            pricing_cfg=cfg,
        )
        expected_usd = round(0.03 + 0.003 + 0.06, 6)
        self.assertAlmostEqual(c_flash["total_cost_usd"], expected_usd, places=6)
        self.assertAlmostEqual(c_flash["total_cost_cny"], round(expected_usd * rate, 6), places=6)

        # gpt-4o-mini: 0.15 USD/1M input, 0.60 USD/1M output
        c_gpt = calculate_cost(
            {"input_tokens": 1_000_000, "output_tokens": 1_000_000},
            model="gpt-4o-mini",
            pricing_cfg=cfg,
        )
        self.assertAlmostEqual(c_gpt["total_cost_usd"], 0.75, places=6)
        self.assertAlmostEqual(c_gpt["total_cost_cny"], round(0.75 * rate, 6), places=6)

        # Verify offline fallback exchange rate = 6.7
        self.assertEqual(DEFAULT_USD_TO_CNY, 6.7)
        os.environ.pop("DSH_OFFLINE_PRICING", None)
        with patch("urllib.request.urlopen", side_effect=OSError("network down")):
            fetched_rate, src = fetch_usd_to_cny_rate(timeout=0.5)
            self.assertIsNone(fetched_rate)
            self.assertEqual(src, "default")
            fallback_cfg = ensure_fresh_exchange_rate(
                {"display_currency": "CNY", "usd_to_cny": 9.9, "rate_updated_at": "", "models": cfg["models"]}
            )
            self.assertEqual(fallback_cfg["usd_to_cny"], 6.7)
            self.assertEqual(fallback_cfg["rate_source"], "default")

    def test_auto_fx_cache_shared_by_dashboard_cli_and_acp(self) -> None:
        base = load_pricing()
        base.update(usd_to_cny=6.25, rate_updated_at="2001-01-01T00:00:00+00:00")
        save_pricing(base)
        before = self.pricing_file.read_bytes()
        append_usage_record({"model": "gpt-4o-mini", "usage": {"input_tokens": 1_000_000}})
        os.environ.pop("DSH_OFFLINE_PRICING")
        with patch("zero_g_offload.pricing.fetch_usd_to_cny_rate", return_value=(7.125, "test")) as fetch:
            state = open_dashboard().structuredContent
            self.assertEqual(state["pricing"]["usd_to_cny"], 7.125)
            self.assertEqual(get_usage_summary().structuredContent["usd_to_cny"], 7.125)
            fetch.assert_called_once()
        self.assertEqual(self.pricing_file.read_bytes(), before)
        os.environ["DSH_OFFLINE_PRICING"] = "1"
        rc, pricing = self.run_cli(["pricing"])
        self.assertEqual(rc, 0)
        self.assertEqual(pricing["usd_to_cny"], 7.125)
        acp = AcpDispatcher().handle_request({"id": 1, "method": "zero_g/usage"})
        self.assertEqual(acp["result"]["today"], state["usage"]["today"])
        self.assertEqual(acp["result"]["today"]["cost_cny"], 1.06875)

        # A custom catalog has independent FX data. Editing a model must not copy live FX into it.
        other = self.root / "other.json"
        other.write_bytes(before)
        self.assertEqual(load_pricing(pricing_file=other)["usd_to_cny"], 6.25)
        rc, edited = self.run_cli(["pricing", "--set-model", "test-fx", "--input-price", "2"])
        self.assertEqual(rc, 0)
        self.assertEqual(edited["usd_to_cny"], 7.125)
        self.assertEqual(json.loads(self.pricing_file.read_bytes())["usd_to_cny"], 6.25)
        self.assertEqual(load_pricing()["usd_to_cny"], 7.125)
        with (
            patch("zero_g_offload.pricing.fetch_usd_to_cny_rate", return_value=(7.25, "manual")),
            patch("zero_g_offload.pricing.fetch_online_model_prices", side_effect=OSError("offline")),
        ):
            sync_online_pricing()
        self.assertEqual(json.loads(self.pricing_file.read_bytes())["usd_to_cny"], 7.25)
        self.assertEqual(load_pricing()["usd_to_cny"], 7.25)

    def test_fx_cache_refresh_recovery_and_manual_override(self) -> None:
        config_dir = self.root / "config"
        os.environ.pop("DSH_PRICING_FILE")
        os.environ.pop("DSH_OFFLINE_PRICING")
        with patch("zero_g_offload.pricing.DEFAULT_CONFIG_DIR", config_dir):
            cfg = save_pricing({"usd_to_cny": 6.3, "rate_updated_at": "2001-01-01"})
            cache = self.root / "data" / "exchange_rate.json"
            with patch("zero_g_offload.pricing.fetch_usd_to_cny_rate", return_value=(7.2, "test")) as fetch:
                with ThreadPoolExecutor(4) as pool:
                    results = list(pool.map(ensure_fresh_exchange_rate, [cfg] * 4))
                self.assertEqual([r["usd_to_cny"] for r in results], [7.2] * 4)
                fetch.assert_called_once()
            self.assertTrue(cache.is_file())
            self.assertNotIn("models", json.loads(cache.read_bytes()))
            with patch("zero_g_offload.pricing.fetch_usd_to_cny_rate", return_value=(None, "default")):
                self.assertEqual(ensure_fresh_exchange_rate(max_age_hours=0)["usd_to_cny"], 7.2)
            save_pricing({**cfg, "usd_to_cny": 6.8})
            self.assertEqual(load_pricing()["usd_to_cny"], 6.8)
            cache.write_bytes(b"{broken")
            self.assertEqual(load_pricing()["usd_to_cny"], 6.8)
            with (
                patch("zero_g_offload.pricing.fetch_usd_to_cny_rate", return_value=(7.1, "test")),
                patch("zero_g_offload.pricing.atomic_write_text", side_effect=PermissionError()),
            ):
                self.assertEqual(ensure_fresh_exchange_rate()["usd_to_cny"], 7.1)
            self.assertEqual(load_pricing()["usd_to_cny"], 6.8)

    def test_fx_outage_backoff_and_explicit_price_edit(self) -> None:
        os.environ.pop("DSH_OFFLINE_PRICING")
        save_pricing({"usd_to_cny": 6.3, "rate_updated_at": "2001-01-01"})
        with (
            patch("zero_g_offload.pricing.fetch_usd_to_cny_rate", return_value=(None, "default")) as fetch,
            patch("zero_g_offload.pricing.time") as clock,
        ):
            clock.monotonic.return_value = 100
            for _ in range(2):
                self.assertEqual(ensure_fresh_exchange_rate()["usd_to_cny"], 6.3)
            fetch.assert_called_once()
            clock.monotonic.return_value = 161
            ensure_fresh_exchange_rate()
            self.assertEqual(fetch.call_count, 2)
            edited = app_update_pricing("CNY", 7.15, load_pricing()["models"])
            self.assertEqual(edited.structuredContent["pricing"]["usd_to_cny"], 7.15)
            self.assertEqual(fetch.call_count, 2)
        for invalid in (0, 0.000001, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                save_pricing({"usd_to_cny": invalid})
        self.assertEqual(load_pricing()["usd_to_cny"], 7.15)

    def test_five_dimension_telemetry_and_conversation_detection(self) -> None:
        conv_dir = self.root / "对话09"
        sub_demo = conv_dir / "demo"
        sub_demo.mkdir(parents=True)
        (conv_dir / ".conversation.json").write_text(
            json.dumps(
                {
                    "conversation_id": "conv-uuid-9",
                    "folder_name": "对话09",
                    "current_title": "计价测试",
                }
            ),
            encoding="utf-8",
        )
        cid, clabel = detect_conversation_meta(sub_demo)
        self.assertEqual(cid, "conv-uuid-9")
        self.assertIn("对话09", clabel)

        append_usage_record(
            {
                "timestamp": "2026-12-01T10:00:00+08:00",
                "conversation_id": cid,
                "conversation_label": clabel,
                "status": "ok",
                "model": "deepseek-flash",
                "usage": {"input_tokens": 100000, "output_tokens": 50000, "total_tokens": 150000},
            }
        )
        append_usage_record(
            {
                "timestamp": "2026-11-25T10:00:00+08:00",
                "conversation_id": "conv-other",
                "conversation_label": "对话02",
                "status": "ok",
                "model": "deepseek-chat",
                "usage": {"input_tokens": 200000, "output_tokens": 100000, "total_tokens": 300000},
            }
        )
        summary = summarize_usage(load_usage_records(), today="2026-12-01")
        self.assertEqual(summary["today"]["calls"], 1)
        self.assertEqual(summary["today"]["effective_tokens"], 150000)
        self.assertEqual(summary["today"]["estimated_saved_main_output_tokens"], int(round(50000 * 0.85)))
        self.assertEqual(summary["this_week"]["calls"], 1)

        # Failed/timeout call must record effective_tokens > 0 in JSONL and add 0 to estimated_saved_main_output_tokens
        ro_repo = self.root / "external_ro_repo"
        ro_repo.mkdir()
        ro_logs = conv_dir / "logs"
        append_usage_record(
            {
                "timestamp": "2026-12-01T12:00:00+08:00",
                "conversation_id": cid,
                "conversation_label": cid,
                "status": "timeout",
                "workdir": str(ro_repo),
                "log_file": str(ro_logs / "dsh_mock.jsonl"),
                "usage": {"input_tokens": 20000, "output_tokens": 10000, "cache_read_tokens": 90000, "total_tokens": 120000},
            }
        )
        loaded_recs = load_usage_records()
        self.assertEqual(loaded_recs[-1]["usage"]["effective_tokens"], 30000)
        self.assertIn("对话09", loaded_recs[-1]["conversation_label"])
        summary_after = summarize_usage(loaded_recs, today="2026-12-01")
        self.assertEqual(load_today_usage(today="2026-12-01"), summary_after["today"])
        self.assertEqual(summarize_usage(loaded_recs, recent_limit=1)["recent"], summary_after["recent"][:1])
        self.assertEqual(summary_after["today"]["calls"], 2)
        self.assertEqual(summary_after["today"]["effective_tokens"], 180000)
        self.assertEqual(summary_after["today"]["estimated_saved_main_output_tokens"], int(round(50000 * 0.85)))

        cid2, clabel2 = detect_conversation_meta(ro_repo, extra_search_dirs=[ro_logs])
        self.assertEqual(cid2, cid)
        self.assertIn("对话09", clabel2)
        self.assertEqual(summary["this_month"]["calls"], 1)
        self.assertEqual(summary["all_time"]["calls"], 2)
        self.assertEqual(len(summary["by_conversation"]), 2)
        self.assertEqual(summary["by_conversation"][0]["conversation_id"], "conv-uuid-9")
        self.assertEqual(len(summary["by_day"]), 84)
        self.assertEqual(len(summary["by_week"]), 8)
        self.assertEqual(len(summary["by_month"]), 12)

    def test_providers_crud_and_secret_masking(self) -> None:
        self.assertEqual(mask_secret("sk-1234567890abcdef"), "sk-1...cdef")
        set_env_secret("CUSTOM_KEY", "sk-secret-abc-9999")
        parsed = parse_dotenv(self.env_file)
        self.assertEqual(parsed["CUSTOM_KEY"], "sk-secret-abc-9999")

        upsert_provider(
            "custom-oai",
            {
                "label": "Custom",
                "adapter": "openai_compat",
                "model": "gpt-4o-mini",
                "base_url": "http://127.0.0.1:8080/v1",
                "api_key_env": "CUSTOM_KEY",
            },
        )
        set_active_provider("custom-oai")
        self.assertEqual(load_providers()["active_provider"], "custom-oai")
        with self.assertRaises(ValueError):
            delete_provider("custom-oai")

        set_active_provider("deepseek-harness")
        delete_provider("custom-oai")
        self.assertNotIn("custom-oai", load_providers()["providers"])

    def test_openai_compat_and_generic_cli_adapters(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        server = http.server.HTTPServer(("127.0.0.1", 0), _MockOpenAIHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            upsert_provider(
                "local-openai",
                {
                    "label": "Local Mock OpenAI",
                    "adapter": "openai_compat",
                    "model": "gpt-4o-mini",
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "api_key_env": "",
                },
            )
            rc, res = self.run_cli(
                [
                    "run",
                    "--provider",
                    "local-openai",
                    "--workdir",
                    str(self.workdir),
                    "--task",
                    "测试 HTTP 适配器",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(res["provider_id"], "local-openai")
            self.assertEqual(res["usage"]["input_tokens"], 400)
            self.assertEqual(res["usage"]["cache_read_tokens"], 100)
            self.assertEqual(res["usage"]["output_tokens"], 200)
            self.assertEqual(res["usage"]["effective_tokens"], 600)
            self.assertEqual(res["usage"]["total_tokens"], 700)
            self.assertIn("标准 OpenAI 兼容接口", res["final_message"])
            self.assertGreater(res["cost"]["total_cost_cny"], 0)
        finally:
            server.shutdown()
            server.server_close()

        # Generic CLI adapter (e.g. WorkBuddy)
        ext_py = self.root / "workbuddy_mock.py"
        ext_py.write_text(
            'import json, sys; _ = sys.stdin.read(); '
            'print(json.dumps({"result": "WorkBuddy 完成", "session_id": "wb-1", "usage": {"input_tokens": 100, "output_tokens": 50}}))',
            encoding="utf-8",
        )
        upsert_provider(
            "workbuddy",
            {
                "label": "WorkBuddy",
                "adapter": "generic_cli",
                "model": "deepseek-chat",
                "command": sys.executable,
                "args_template": [str(ext_py)],
                "api_key_env": "",
            },
        )
        rc_wb, res_wb = self.run_cli(
            ["run", "--provider", "workbuddy", "--workdir", str(self.workdir), "--task", "执行外部CLI"]
        )
        self.assertEqual(rc_wb, 0)
        self.assertEqual(res_wb["session_id"], "wb-1")
        self.assertIn("WorkBuddy 完成", res_wb["final_message"])

    def test_daily_cost_limit_circuit_breaker_and_presets(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        # 1) Cache-heavy usage (15M cache_read, only 1M effective input+output) must NOT trip conservative 10M effective token cap
        append_usage_record(
            {
                "model": "deepseek-flash",
                "usage": {
                    "input_tokens": 500_000,
                    "output_tokens": 500_000,
                    "cache_read_tokens": 15_000_000,
                    "total_tokens": 16_000_000,
                },
            }
        )
        apply_policy_preset("conservative")
        con_pol = load_policy()
        self.assertEqual(con_pol["daily_cost_limit_cny"], 20.0)
        self.assertEqual(con_pol["daily_token_limit"], 10_000_000)
        self.assertEqual(con_pol["daily_call_limit"], 100)
        self.assertEqual(con_pol["delegation_mode"], "auto")
        self.assertEqual(con_pol["max_call_duration_sec"], 300)
        self.assertEqual(con_pol["idle_timeout_sec"], 120)
        self.assertEqual(con_pol["context_load_threshold_pct"], 75)

        save_policy({**con_pol, "daily_limit_mode": "tokens"})
        rc_cache_ok, _res_cache_ok = self.run_cli(["run", "--workdir", str(self.workdir), "--task", "高缓存命中不应误触发有效Token熔断"])
        self.assertEqual(rc_cache_ok, 0)

        # 2) Exceeding effective token limit (input+output >= 10M) trips daily_token_limit with primary_agent_tip
        append_usage_record(
            {
                "model": "deepseek-chat",
                "usage": {"input_tokens": 5_000_000, "output_tokens": 5_000_000, "total_tokens": 10_000_000},
            }
        )
        rc_tok, res_tok = self.run_cli(["run", "--workdir", str(self.workdir), "--task", "应被有效Token上限熔断"])
        self.assertEqual(rc_tok, 2)
        self.assertEqual(res_tok["error_code"], "POLICY_DAILY_LIMIT_EXCEEDED")
        self.assertEqual(res_tok["limit_type"], "daily_token_limit")
        self.assertIn("每日有效 Token 上限", res_tok["primary_agent_tip"])

        # 3) Cost limit breaker returns explicit limit_type=daily_cost_limit_cny and primary_agent_tip
        append_usage_record(
            {
                "model": "deepseek-chat",
                "usage": {"input_tokens": 2_000_000, "output_tokens": 5_000_000, "total_tokens": 7_000_000},
            }
        )
        save_policy({**load_policy(), "daily_limit_mode": "cost"})
        apply_policy_preset("conservative")
        self.assertEqual(load_policy()["daily_limit_mode"], "cost")
        rc_cost, res_cost = self.run_cli(["run", "--workdir", str(self.workdir), "--task", "应被费用上限熔断"])
        self.assertEqual(rc_cost, 2)
        self.assertEqual(res_cost["error_code"], "POLICY_DAILY_LIMIT_EXCEEDED")
        self.assertEqual(res_cost["limit_type"], "daily_cost_limit_cny")
        self.assertIn("每日费用上限", res_cost["primary_agent_tip"])

        # 4) Balanced (50 CNY / 30M / 300 calls / 600s / 180s) & Aggressive (unlimited / 900s / 240s)
        apply_policy_preset("balanced")
        bal_pol = load_policy()
        self.assertEqual(bal_pol["daily_cost_limit_cny"], 50.0)
        self.assertEqual(bal_pol["daily_token_limit"], 30_000_000)
        self.assertEqual(bal_pol["daily_call_limit"], 300)
        self.assertEqual(bal_pol["max_call_duration_sec"], 600)
        self.assertEqual(bal_pol["idle_timeout_sec"], 180)

        apply_policy_preset("aggressive")
        agg_pol = load_policy()
        self.assertEqual(agg_pol["context_load_threshold_pct"], 40)
        self.assertEqual(agg_pol["daily_limit_mode"], "cost")
        self.assertEqual(agg_pol["daily_cost_limit_cny"], 0.0)
        self.assertEqual(agg_pol["daily_token_limit"], 0)
        self.assertEqual(agg_pol["daily_call_limit"], 0)
        self.assertEqual(agg_pol["max_call_duration_sec"], 900)
        self.assertEqual(agg_pol["idle_timeout_sec"], 240)
        rc_agg, _res_agg = self.run_cli(["run", "--workdir", str(self.workdir), "--task", "激进档无上限放行"])
        self.assertEqual(rc_agg, 0)

        # 5) delegation_mode <-> allow_auto_delegate sync & permission_mode -> allowed_modes mapping
        thresh_pol = save_policy({**agg_pol, "delegation_mode": "threshold", "permission_mode": "read-only"})
        self.assertFalse(thresh_pol["allow_auto_delegate"])
        self.assertEqual(thresh_pol["allowed_modes"], ["read-only"])
        rc_ro, res_ro = self.run_cli(
            ["run", "--workdir", str(self.workdir), "--mode", "workspace-write", "--task", "只读模式下禁止写入"]
        )
        self.assertEqual(rc_ro, 2)
        self.assertEqual(res_ro["error_code"], "POLICY_MODE_DENIED")
        self.assertEqual(res_ro["recovery_scope"], "session")

        # Read-only run must NOT pollute source workdir with .zero-g-state.json or .zero-g-logs, yet resume must work
        clean_ro_dir = self.root / "clean_ro_src"
        clean_ro_dir.mkdir()
        ro_log_dir = self.root / "ro_conv_logs"
        rc_ro_clean, res_ro_clean = self.run_cli(
            [
                "run",
                "--workdir",
                str(clean_ro_dir),
                "--task-name",
                "ro-clean-check",
                "--role",
                "researcher",
                "--mode",
                "read-only",
                "--log-dir",
                str(ro_log_dir),
                "--task",
                "只读调研不污染源目录",
            ]
        )
        self.assertEqual(rc_ro_clean, 0)
        self.assertEqual(list(clean_ro_dir.iterdir()), [])
        self.assertTrue((ro_log_dir / ".zero-g-state.json").is_file())
        rc_ro_res, res_ro_res = self.run_cli(
            [
                "resume",
                "--workdir",
                str(clean_ro_dir),
                "--task-name",
                "ro-clean-check",
                "--log-dir",
                str(ro_log_dir),
                "--task",
                "继续只读调研",
            ]
        )
        self.assertEqual(rc_ro_res, 0)
        self.assertEqual(res_ro_res["turns"], 2)
        self.assertEqual(list(clean_ro_dir.iterdir()), [])

        ws_pol = save_policy({**thresh_pol, "permission_mode": "workspace-write"})
        self.assertEqual(ws_pol["allowed_modes"], ["read-only", "workspace-write"])
        rc_ws_deny, res_ws_deny = self.run_cli(
            ["run", "--workdir", str(self.workdir), "--mode", "danger-full-access", "--task", "仅工作区模式下禁止完全访问"]
        )
        self.assertEqual(rc_ws_deny, 2)
        self.assertEqual(res_ws_deny["error_code"], "POLICY_MODE_DENIED")

        fp_pol = save_policy({**ws_pol, "delegation_mode": "auto", "permission_mode": "follow-primary"})
        self.assertTrue(fp_pol["allow_auto_delegate"])
        self.assertEqual(fp_pol["allowed_modes"], ["read-only", "workspace-write", "danger-full-access"])

        # 6) --output-file and --save-message-to write UTF-8 files with full untruncated content
        out_json = self.root / "out" / "long_res.json"
        out_md = self.root / "out" / "long_msg.md"
        os.environ["MOCK_SCENARIO"] = "long_output"
        rc_long, res_long = self.run_cli(
            [
                "run",
                "--workdir",
                str(self.workdir),
                "--max-chars",
                "80",
                "--output-file",
                str(out_json),
                "--save-message-to",
                str(out_md),
                "--task",
                "超长输出落盘",
            ]
        )
        os.environ.pop("MOCK_SCENARIO", None)
        self.assertEqual(rc_long, 0)
        self.assertLessEqual(len(res_long["final_message"]), 80)
        self.assertTrue(out_json.is_file())
        self.assertTrue(out_md.is_file())
        self.assertEqual(len(out_md.read_text(encoding="utf-8")), 600)
        self.assertEqual(json.loads(out_json.read_text(encoding="utf-8"))["saved_message_file"], str(out_md.resolve()))

        # 7) Idle no-output timeout aborts cleanly, keeps live log + early session_id, and returns task-scoped tip
        save_policy({**load_policy(), "idle_timeout_sec": 1})
        os.environ["MOCK_SCENARIO"] = "idle_hang"
        rc_idle, res_idle = self.run_cli(
            ["run", "--workdir", str(self.workdir), "--task-name", "idle-hang-task", "--task", "模拟子代理卡死无输出"]
        )
        os.environ.pop("MOCK_SCENARIO", None)
        self.assertEqual(rc_idle, 1)
        self.assertEqual(res_idle["status"], "timeout")
        self.assertEqual(res_idle["error_code"], "SUBAGENT_IDLE_TIMEOUT")
        self.assertEqual(res_idle["limit_type"], "idle_timeout_sec")
        self.assertEqual(res_idle["recovery_scope"], "task")
        self.assertTrue(res_idle["session_id"])
        self.assertTrue(Path(res_idle["log_file"]).is_file())
        live_log = Path(res_idle["log_file"]).read_text(encoding="utf-8")
        self.assertIn("delegate_meta", live_log)
        self.assertIn('"type": "session"', live_log)
        self.assertIn("无输出空闲超时", res_idle["primary_agent_tip"])
        self.assertIn("ZERO-G 任务超时提示", res_idle["primary_agent_tip"])

    def test_codex_plugin_uses_only_metadata_and_points_to_shared_install(self) -> None:
        from scripts.install_codex import write_marketplace
        from zero_g_offload.providers import codex_server_config

        directory = self.root / "Codex 本地安装"
        write_marketplace(directory)
        write_marketplace(directory)
        marketplace = json.loads((directory / ".agents/plugins/marketplace.json").read_bytes())
        plugin = directory / marketplace["plugins"][0]["source"]["path"]
        files = {p.relative_to(plugin).as_posix() for p in plugin.rglob("*") if p.is_file()}
        self.assertEqual(files, {".codex-plugin/plugin.json", ".mcp.json", "skills/zero-g-offload/SKILL.md"})
        manifest = json.loads((plugin / ".codex-plugin/plugin.json").read_bytes())
        self.assertEqual(manifest["version"], __version__)
        self.assertEqual(manifest["name"], marketplace["plugins"][0]["name"])
        server = json.loads((plugin / manifest["mcpServers"]).read_bytes())["mcpServers"]["zero_g_offload"]
        self.assertEqual(server, codex_server_config())
        self.assertEqual(Path(server["command"]), Path(sys.executable))
        self.assertEqual(Path(server["args"][-1]), PLUGIN_ROOT / "mcp_server/server.py")
        skill = (plugin / manifest["skills"] / manifest["name"] / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn((PLUGIN_ROOT / "scripts/zero_g_offload.py").as_posix(), skill)
        if sys.version_info >= (3, 11):
            import tomllib

            rc, exported = self.run_cli(["export-mcp-config", "--host", "codex"])
            self.assertEqual(rc, 0)
            self.assertEqual(tomllib.loads(exported["toml"])["mcp_servers"]["zero_g_offload"], server)
        (plugin / ".env").write_text("PRIVATE=fixture", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unexpected file"):
            write_marketplace(directory)

    def test_codex_installer_preserves_conflicting_registrations(self) -> None:
        from scripts import install_codex

        market = self.root / "codex-marketplace"
        with (
            patch.object(install_codex, "MARKET_ROOT", market),
            patch.object(install_codex, "codex") as codex_cli,
        ):
            codex_cli.return_value = {"marketplaces": [{"name": "zero-g-local", "root": str(self.workdir)}]}
            with self.assertRaisesRegex(RuntimeError, "another installation"):
                install_codex.install()
            codex_cli.assert_called_once_with("plugin", "marketplace", "list")
            codex_cli.reset_mock()
            codex_cli.side_effect = [{"marketplaces": []}, [{"name": "zero_g_offload"}]]
            with self.assertRaisesRegex(RuntimeError, "Existing MCP"):
                install_codex.install()
            self.assertEqual(codex_cli.call_count, 2)
        self.assertFalse(market.exists())

    def test_export_client_ready_mcp_and_acp_configs(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-local-never-export", encoding="utf-8")
        rc, all_hosts = self.run_cli(["export-mcp-config"])
        self.assertEqual(rc, 0)
        self.assertNotIn("sk-local-never-export", json.dumps(all_hosts))
        for host in ("mcp", "claude-code", "harness-workbuddy", "acp", "zed", "jetbrains", "antigravity"):
            with self.subTest(host=host):
                rc, config = self.run_cli(["export-mcp-config", "--host", host, "--config-only"])
                self.assertEqual(rc, 0)
                self.assertEqual(config, all_hosts["hosts"][host]["config"])
                acp = host in ("acp", "zed", "jetbrains")
                key = "agent_servers" if acp else "mcpServers"
                self.assertEqual(set(config), {key})
                entry = config[key]["monitor" if host == "antigravity" else "zero-g-offload"]
                self.assertEqual(entry["command"], sys.executable)
                script = "acp_server/server.py" if acp else "mcp_server/server.py"
                self.assertEqual(len(entry["args"]), 1)
                path = entry["args"][0].replace("${PLUGIN_ROOT}", str(PLUGIN_ROOT))
                self.assertEqual(Path(path), PLUGIN_ROOT / script)
                self.assertEqual(entry.get("type"), "custom" if host == "zed" else None)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(["export-mcp-config", "--host", "codex", "--config-only"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue(), all_hosts["hosts"]["codex"]["toml"])
        rc, error = self.run_cli(["export-mcp-config", "--config-only"])
        self.assertEqual(rc, 2)
        self.assertEqual(error["status"], "error")

    def test_export_mcp_config_and_mcp_server_tools(self) -> None:
        rc_exp, exp = self.run_cli(["export-mcp-config", "--host", "all"])
        self.assertEqual(rc_exp, 0)
        self.assertIn("claude-code", exp["hosts"])
        self.assertIn("codex", exp["hosts"])
        self.assertIn("acp", exp["hosts"])
        self.assertIn("harness-workbuddy", exp["hosts"])

        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        append_usage_record({"model": "deepseek-flash", "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}})
        summary_no_debug = summarize_usage(load_usage_records(), recent_limit=0)
        self.assertEqual(summary_no_debug["recent"], [])
        self.assertTrue(summary_no_debug["by_week"][-1].get("start_date"))
        self.assertTrue(summary_no_debug["by_week"][-1].get("end_date"))

        html = dashboard_html()
        self.assertIn("Zero-G Offload", html)
        self.assertIn("控制面板", html)
        self.assertIn("Control Panel", html)
        self.assertIn("calMonths", html)
        self.assertIn("contextLoadInput", html)
        self.assertIn("maxDurationInput", html)
        self.assertIn("idleTimeoutInput", html)
        self.assertIn("delegateModeAutoBtn", html)
        self.assertIn("delegateModeThresholdBtn", html)
        self.assertIn("thresholdFieldsGroup", html)
        self.assertIn("lblModeFollowPrimary", html)
        self.assertIn("currencyToggleBtn", html)
        self.assertIn("settings-tools-row", html)
        self.assertIn("对话消耗统计", html)
        self.assertIn("目前状态", html)
        self.assertIn("剩余设定额度", html)
        self.assertIn("累计消耗子代理 Token", html)
        self.assertIn("自定义", html)
        self.assertIn("dailyQuotaModeBtn", html)
        self.assertIn("policyModalBackdrop", html)
        self.assertIn("策略配置", html)
        self.assertIn("插件开关", html)
        self.assertIn("繁體中文", html)
        self.assertNotIn("(`allow_auto_delegate`)", html)
        self.assertNotIn("switchAutoText", html)
        self.assertNotIn("modesHelpToggleBtn", html)
        self.assertNotIn("modesHelpBox", html)
        self.assertNotIn("tabBtnControlPanel", html)
        self.assertNotIn("configPathHint", html)
        self.assertNotIn("debugLogPathHint", html)
        self.assertNotIn("opacity: 0.28", html)
        self.assertNotIn("statusBadge", html)
        self.assertNotIn("providerBadge", html)
        self.assertNotIn("intensityBadge", html)
        self.assertNotIn("settingRateHint", html)
        self.assertNotIn("单次调用与计价明细（DEBUG）", html)
        self.assertIn('>⚙</button>', html)
        self.assertIn('>?</button>', html)
        self.assertIn('>↻</button>', html)
        self.assertEqual(APP_URI, "ui://zero-g-offload/dashboard.html")

        # JSONC comments stripping & preservation on save
        sample_jsonc = '// comment http://x\n{"a": "http://y", /* block */ "b": 2}\n'
        self.assertEqual(json.loads(strip_jsonc_comments(sample_jsonc)), {"a": "http://y", "b": 2})

        res_open = open_dashboard()
        self.assertFalse(res_open.isError)
        self.assertFalse(res_open.structuredContent["debug_enabled"])
        self.assertEqual(res_open.structuredContent["usage"]["recent"], [])
        self.assertIn("settings", res_open.structuredContent)
        self.assertIn("debug_log_file", res_open.structuredContent)
        self.assertIn(res_open.structuredContent["settings"]["ui"]["language"], ("zh-CN", "zh-TW", "en-US"))

        # Verify DEBUG mode off writes nothing, and enabled writes sanitized diagnostic logs
        self.assertFalse(debug_log("test", "should_skip", {"api_key": "sk-secret"}))
        self.assertFalse(self.debug_log_file.exists())

        res_set = app_update_settings(
            {
                "language": "zh-TW",
                "display_currency": "USD",
                "auto_refresh_enabled": False,
                "refresh_interval_sec": 30,
                "show_call_details": True,
                "debug_mode": True,
            },
            enabled=False,
        )
        self.assertFalse(res_set.isError)
        self.assertTrue(res_set.structuredContent["debug_enabled"])
        self.assertTrue(res_set.structuredContent["settings"]["ui"]["debug_mode"])
        self.assertFalse(res_set.structuredContent["policy"]["enabled"])
        self.assertFalse(load_policy()["enabled"])
        self.assertEqual(len(res_set.structuredContent["usage"]["recent"]), 1)
        self.assertEqual(load_settings()["ui"]["language"], "zh-TW")
        self.assertEqual(load_settings()["ui"]["refresh_interval_sec"], 30)
        self.assertTrue(self.debug_log_file.is_file())

        sanitized = sanitize_debug_data({"api_key": "sk-secret", "total_tokens": 120})
        self.assertEqual(sanitized["api_key"], "***REDACTED***")
        self.assertEqual(sanitized["total_tokens"], 120)
        self.assertTrue(debug_log("test", "enabled_event", {"api_key": "sk-secret", "total_tokens": 120}))
        log_text = self.debug_log_file.read_text(encoding="utf-8")
        self.assertNotIn("sk-secret", log_text)
        self.assertIn("***REDACTED***", log_text)

        # Comments remain preserved in settings.jsonc
        self.assertIn("// Dashboard UI language:", self.settings_file.read_text(encoding="utf-8"))
        # Restore zh-CN, enabled=True, debug_mode=False & show_call_details=False for subsequent assertions
        app_update_settings(
            {
                "language": "zh-CN",
                "display_currency": "CNY",
                "auto_refresh_enabled": True,
                "refresh_interval_sec": 15,
                "show_call_details": False,
                "debug_mode": False,
            },
            enabled=True,
        )

        res_debug = app_get_dashboard_state(include_debug=True)
        self.assertTrue(res_debug.structuredContent["debug_enabled"])
        self.assertEqual(len(res_debug.structuredContent["usage"]["recent"]), 1)

        res_up = app_upsert_provider(
            "my-qwen",
            {
                "source": "custom",
                "label": "Qwen API",
                "adapter": "openai_compat",
                "model": "qwen-plus",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            },
            api_key="sk-qwen-12345678",
        )
        self.assertFalse(res_up.isError)
        self.assertEqual(parse_dotenv(self.env_file)["CUSTOM_MY_QWEN_API_KEY"], "sk-qwen-12345678")
        self.assertNotIn("sk-qwen-12345678", json.dumps(res_up.structuredContent))

        res_sw = app_set_active_provider("my-qwen")
        self.assertEqual(res_sw.structuredContent["active_provider"], "my-qwen")

        app_set_active_provider("deepseek-harness")
        res_del = app_delete_provider("my-qwen")
        self.assertFalse(res_del.isError)

        res_cur = app_set_display_currency("USD")
        self.assertFalse(res_cur.isError)
        self.assertEqual(res_cur.structuredContent["pricing"]["display_currency"], "USD")

        res_pol = app_update_policy({**load_policy(), "daily_cost_limit_cny": 15.0})
        self.assertFalse(res_pol.isError)
        self.assertEqual(res_pol.structuredContent["policy"]["daily_cost_limit_cny"], 15.0)
        self.assertEqual(app_get_dashboard_state().structuredContent["policy"]["daily_cost_limit_cny"], 15.0)

        res_pre = app_apply_preset("balanced")
        self.assertEqual(res_pre.structuredContent["policy"]["intensity"], "balanced")
        self.assertIn("已切换为「均衡」策略", res_pre.content[0].text)

        app_update_settings({"language": "en-US"}, enabled=True)
        res_pre_en = app_apply_preset("balanced")
        self.assertIn("Switched to Balanced preset", res_pre_en.content[0].text)
        app_update_settings({"language": "zh-CN"}, enabled=True)

    def test_acp_server_initialize_and_status(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        dispatcher = AcpDispatcher()
        init_resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertIsNotNone(init_resp)
        assert init_resp is not None
        self.assertEqual(init_resp["result"]["agentInfo"]["name"], "zero-g-offload")
        self.assertEqual(init_resp["result"]["agentInfo"]["version"], __version__)
        self.assertIn("session/prompt", init_resp["result"]["supportedMethods"])

        status_resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 2, "method": "zero_g/status", "params": {}})
        self.assertIsNotNone(status_resp)
        assert status_resp is not None
        self.assertTrue(status_resp["result"]["ready"])

        pol_resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 3, "method": "zero_g/policy", "params": {}})
        self.assertIsNotNone(pol_resp)
        assert pol_resp is not None
        self.assertIn("context_load_threshold_pct", pol_resp["result"])

        # ACP read-only call must isolate logs away from clean workdir & include recovery_scope on policy denial
        acp_ro_dir = self.root / "acp_ro_src"
        acp_ro_dir.mkdir()
        acp_ro_logs = self.root / "acp_ro_logs"
        new_resp = dispatcher.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "session/new",
                "params": {"cwd": str(acp_ro_dir)},
            }
        )
        sid = new_resp["result"]["sessionId"]
        prompt_resp = dispatcher.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "session/prompt",
                "params": {"sessionId": sid, "role": "researcher", "log_dir": str(acp_ro_logs), "prompt": "只读检测"},
            }
        )
        self.assertEqual(prompt_resp["result"]["stopReason"], "end_turn")
        self.assertEqual(list(acp_ro_dir.iterdir()), [])

        save_policy({**load_policy(), "permission_mode": "read-only"})
        deny_resp = dispatcher.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "session/prompt",
                "params": {"sessionId": sid, "role": "coder", "prompt": "写入应被拦截"},
            }
        )
        self.assertEqual(deny_resp["result"]["stopReason"], "refusal")
        self.assertEqual(deny_resp["result"]["recovery_scope"], "session")

    def test_acp_v1_stdio_delivers_text_before_end_turn(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        rc, cfg = self.run_cli(["export-mcp-config", "--host", "zed", "--config-only"])
        self.assertEqual(rc, 0)
        agent = cfg["agent_servers"]["zero-g-offload"]
        cwd = str(self.workdir)
        session = AcpDispatcher().handle_request({
            "id": 1, "method": "session/new", "params": {"cwd": cwd, "role": "researcher"},
        })
        sid = session["result"]["sessionId"]
        prompt = {"sessionId": sid, "prompt": [{"type": "text", "text": "检查 ★"}]}
        calls = [
            ("initialize", {"protocolVersion": 1, "clientCapabilities": {}}),
            ("session/resume", {"sessionId": sid, "cwd": cwd, "mcpServers": []}),
            ("session/prompt", prompt),
            ("session/prompt", {**prompt, "sessionId": "does-not-exist"}),
            ("session/resume", {"sessionId": sid, "cwd": str(self.root), "mcpServers": []}),
            ("session/prompt", {"sessionId": sid, "prompt": "legacy text request"}),
        ]
        data = "".join(
            json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n"
            for i, (method, params) in enumerate(calls, start=1)
        ).encode()
        proc = subprocess.run(
            [agent["command"], *agent["args"]], cwd=cwd, input=data,
            capture_output=True, timeout=20, env={**os.environ, "PYTHONIOENCODING": "cp1252"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r.get("id") for r in replies], [1, 2, None, 3, 4, 5, 6])
        self.assertEqual(replies[0]["result"]["agentCapabilities"], {"sessionCapabilities": {"resume": {}}})
        self.assertEqual(replies[1]["result"], {})
        self.assertEqual(replies[2], {
            "jsonrpc": "2.0", "method": "session/update",
            "params": {"sessionId": sid, "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "完成摘要：测试通过。"},
            }},
        })
        self.assertEqual(replies[3]["result"], {"stopReason": "end_turn"})
        self.assertEqual(replies[4]["error"]["code"], -32602)
        self.assertEqual(replies[5]["error"]["code"], -32602)
        self.assertEqual(replies[6]["result"]["output"], "完成摘要：测试通过。")
        self.assertEqual(len(load_usage_records()), 2)

    def test_acp_v1_refusal_failed_call_and_cancellation(self) -> None:
        updates = []
        dispatcher = AcpDispatcher(notify=updates.append)

        def rpc(method, **params):
            return dispatcher.handle_request({"id": 1, "method": method, "params": params})

        rpc("initialize", protocolVersion=1)
        sid = rpc("session/new", cwd=str(self.workdir), mcpServers=[])["result"]["sessionId"]
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": "test"}]}
        self.assertIsNone(dispatcher.handle_request({"method": "session/prompt", "params": params}))
        self.assertEqual(load_usage_records(), [])
        save_policy({**load_policy(), "permission_mode": "read-only"})
        refusal = rpc("session/prompt", **params)
        self.assertEqual(refusal["result"], {"stopReason": "refusal"})
        self.assertEqual(len(updates), 1)
        self.assertTrue(updates.pop()["params"]["update"]["content"]["text"])
        self.assertEqual(load_usage_records(), [])

        run = dispatcher.prepare_request({"id": 2, "method": "session/prompt", "params": params})
        dispatcher.handle_request({"method": "session/cancel", "params": {"sessionId": sid}})
        self.assertEqual(run()["result"], {"stopReason": "cancelled"})
        self.assertEqual(updates, [])
        self.assertEqual(load_usage_records(), [])

        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        with patch.dict(os.environ, {"MOCK_SCENARIO": "missing_credential"}):
            failure = rpc("session/prompt", role="researcher", **params)
        self.assertEqual(failure["error"]["code"], -32603)
        self.assertIn("MISSING_CREDENTIAL", failure["error"]["data"]["error_code"])
        self.assertTrue(failure["error"]["message"])
        self.assertEqual(updates, [])

    def test_acp_stdio_cancels_running_prompt_and_preserves_next_turn(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        dispatcher = AcpDispatcher()
        created = dispatcher.handle_request({
            "id": 1, "method": "session/new", "params": {"cwd": str(self.workdir), "role": "researcher"},
        })
        sid = created["result"]["sessionId"]
        logs = self.root / "cancel_logs"

        def rpc(method: str, **fields) -> bytes:
            return (json.dumps({"jsonrpc": "2.0", "method": method, **fields}) + "\n").encode()

        params = {"sessionId": sid, "prompt": "测试取消", "log_dir": str(logs)}
        with subprocess.Popen(
            [sys.executable, str(PLUGIN_ROOT / "acp_server" / "server.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**os.environ, "MOCK_SCENARIO": "hang_until_resume"},
        ) as proc:
            try:
                proc.stdin.write(rpc("session/prompt", id=2, params=params))
                proc.stdin.flush()
                deadline = time.monotonic() + 8
                while not any("session-mock-001" in p.read_text(encoding="utf-8") for p in logs.glob("*.jsonl")):
                    if proc.poll() is not None or time.monotonic() >= deadline:
                        self.fail("Mock did not start")
                    time.sleep(0.01)
                out, err = proc.communicate(
                    rpc("session/cancel", params={"sessionId": sid})
                    + rpc("session/prompt", id=3, params=params)
                    + rpc("session/load", id=4, params={"sessionId": sid}),
                    timeout=10,
                )
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertEqual(proc.returncode, 0, err.decode("utf-8", "replace"))
        replies = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([r["id"] for r in replies], [2, 3, 4])
        self.assertEqual(replies[0]["result"]["stopReason"], "cancelled")
        self.assertEqual(replies[0]["result"]["error_code"], "SUBAGENT_CANCELLED")
        self.assertEqual(replies[1]["result"]["stopReason"], "end_turn")
        self.assertEqual(replies[2]["result"]["turns"], 2)
        self.assertEqual([r["status"] for r in load_usage_records()], ["cancelled", "ok"])

    def test_acp_cancel_before_execution_is_scoped_to_one_turn(self) -> None:
        dispatcher = AcpDispatcher()
        prompt = {"id": 1, "method": "session/prompt", "params": {"sessionId": "a", "prompt": "test"}}
        first = dispatcher.prepare_request(prompt)
        second = dispatcher.prepare_request({**prompt, "params": {"sessionId": "a", "prompt": ""}})
        dispatcher.handle_request({"method": "session/cancel", "params": {"sessionId": "a"}})
        self.assertEqual(first()["result"]["stopReason"], "cancelled")
        self.assertEqual(second()["error"]["code"], -32602)
        self.assertEqual(load_usage_records(), [])
        # An invalid prompt must also release its cancellation slot.
        third = dispatcher.prepare_request(prompt)
        dispatcher.handle_request({"method": "session/cancel", "params": {"sessionId": "a"}})
        self.assertEqual(third()["result"]["stopReason"], "cancelled")
        self.assertEqual(load_usage_records(), [])

    def test_acp_cancel_interrupts_http_read(self) -> None:
        started = threading.Event()
        release = threading.Event()

        class SlowResponse(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"{")
                started.set()
                release.wait(8)

            def log_message(self, *args):
                pass

        with http.server.HTTPServer(("127.0.0.1", 0), SlowResponse) as server, ThreadPoolExecutor(2) as pool:
            upsert_provider("slow", {
                "source": "custom", "label": "slow", "model": "mock-http", "adapter": "openai_compat",
                "base_url": f"http://127.0.0.1:{server.server_port}/v1",
            })
            dispatcher = AcpDispatcher()
            sid = dispatcher.handle_request({
                "id": 1, "method": "session/new", "params": {"cwd": str(self.workdir), "provider": "slow"},
            })["result"]["sessionId"]
            server.timeout = 5
            pool.submit(server.handle_request)
            prompt = pool.submit(dispatcher.handle_request, {
                "id": 2, "method": "session/prompt", "params": {"sessionId": sid, "prompt": "test"},
            })
            try:
                self.assertTrue(started.wait(5))
                dispatcher.handle_request({"method": "session/cancel", "params": {"sessionId": "other"}})
                self.assertFalse(prompt.done())
                dispatcher.handle_request({"method": "session/cancel", "params": {"sessionId": sid}})
                self.assertEqual(prompt.result(timeout=3)["result"]["stopReason"], "cancelled")
            finally:
                release.set()
        records = load_usage_records()
        self.assertEqual([r["status"] for r in records], ["cancelled"])
        end = json.loads(Path(records[0]["log_file"]).read_text(encoding="utf-8").splitlines()[-1])
        self.assertFalse(end["timed_out"])
        self.assertEqual(end["timeout_reason"], "cancelled")

    def test_cancel_when_child_is_not_reading_large_input(self) -> None:
        cancel = threading.Event()
        child = (
            "import time\nfrom pathlib import Path\n"
            "print('ready', flush=True)\ntime.sleep(3)\nPath('ran_to_completion').touch()"
        )
        _, out, _, reason = run_process_with_idle_timeout(
            [sys.executable, "-c", child], input_bytes=b"x" * 2_000_000, cwd=self.workdir, env=dict(os.environ),
            timeout_sec=8, idle_timeout_sec=5, cancel_event=cancel, on_stdout_line=lambda line: cancel.set(),
        )
        self.assertEqual(out.strip(), "ready")
        self.assertFalse((self.workdir / "ran_to_completion").exists())
        self.assertEqual(reason, "cancelled")

    def test_sandbox_search_stops_at_hit_limit_and_respects_cancel(self) -> None:
        cancel = threading.Event()
        ctx = SandboxContext(self.workdir, cancel_event=cancel)
        (self.workdir / "one.txt").write_text("first hit", encoding="utf-8")

        def walk_first_directory(_target):
            yield str(self.workdir), [], ["one.txt"]
            self.fail("Search continued beyond the hit limit")

        with patch("zero_g_offload.adapters.sandbox_tools.os.walk", walk_first_directory):
            hits = execute_sandbox_tool(ctx, "grep_search", {"pattern": "hit", "max_hits": 1})
        self.assertIn("one.txt:1: first hit", hits)
        cancel.set()
        execute_sandbox_tool(ctx, "write_file", {"path": "cancelled.txt", "content": "late"})
        self.assertFalse((self.workdir / "cancelled.txt").exists())

    def test_concurrent_state_and_telemetry_safety(self) -> None:
        state_file = self.root / "concurrent_state.json"
        store = TaskStateStore(state_file)
        errors: list[Exception] = []

        def _worker(idx: int) -> None:
            try:
                store.upsert_session(f"task-{idx}", f"sid-{idx}", "coder", "workspace-write", f"log-{idx}.jsonl")
                store.record_run(f"task-{idx}", f"sid-{idx}", "coder", "workspace-write", "ok", f"log-{idx}.jsonl")
                append_usage_record(
                    {
                        "conversation_id": "conv-concurrent",
                        "status": "ok",
                        "task_name": f"task-{idx}",
                        "usage": {"input_tokens": 100, "output_tokens": 50},
                    }
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        tasks = store.list_tasks()
        self.assertEqual(len(tasks), 8)
        records = load_usage_records()
        self.assertEqual(len(records), 8)

    def test_batch_parallel_execution_and_collision_guard(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        ro_target = self.root / "batch_ro_src"
        ro_target.mkdir()
        batch_logs = self.root / "batch_logs"
        out_file = self.root / "batch_summary.json"
        spec_ro = self.root / "batch_ro.json"
        spec_ro.write_text(
            json.dumps(
                {
                    "tasks": [
                        {"task_name": "slice-a", "role": "researcher", "mode": "read-only", "workdir": str(ro_target), "task": "调研模块 A"},
                        {"task_name": "slice-b", "role": "researcher", "mode": "read-only", "workdir": str(ro_target), "task": "调研模块 B"},
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        rc, summary = self.run_cli(
            [
                "batch",
                "--spec",
                str(spec_ro),
                "--max-workers",
                "2",
                "--log-dir",
                str(batch_logs),
                "--output-file",
                str(out_file),
            ]
        )
        self.assertEqual(rc, 0)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["succeeded"], 2)
        self.assertEqual(summary["aggregate_usage"]["effective_tokens"], 6000)
        self.assertGreater(summary["aggregate_cost"]["total_cost_cny"], 0)
        self.assertEqual([r["task_name"] for r in summary["results"]], ["slice-a", "slice-b"])
        self.assertEqual(list(ro_target.iterdir()), [])
        self.assertTrue(out_file.is_file())

        # Shared writable workdir collision must be blocked unless --allow-shared-workdir is passed
        spec_rw = self.root / "batch_rw.json"
        spec_rw.write_text(
            json.dumps(
                [
                    {"task_name": "w1", "role": "coder", "workdir": str(self.workdir), "task": "写 1"},
                    {"task_name": "w2", "role": "coder", "workdir": str(self.workdir), "task": "写 2"},
                ]
            ),
            encoding="utf-8",
        )
        rc_col, res_col = self.run_cli(["batch", "--spec", str(spec_rw)])
        self.assertEqual(rc_col, 2)
        self.assertEqual(res_col["error_code"], "BATCH_WORKDIR_COLLISION")

    def test_import_logs_and_debug_log_sanitization_and_rotation(self) -> None:
        # 1) debug_log preserves effective_tokens while scrubbing inline Bearer & sk- secrets, and rotates >2MB
        sanitized = sanitize_debug_data(
            {
                "effective_tokens": 1234,
                "note": "Authorization: Bearer my-secret-token-value and sk-proj-abc1234567890xyz",
            }
        )
        self.assertEqual(sanitized["effective_tokens"], 1234)
        self.assertNotIn("my-secret-token-value", sanitized["note"])
        self.assertNotIn("sk-proj-abc1234567890xyz", sanitized["note"])
        self.assertIn("***REDACTED***", sanitized["note"])

        self.debug_log_file.write_bytes(b"X" * (2 * 1024 * 1024 + 64))
        self.assertTrue(debug_log("rot", "after_overflow", {"effective_tokens": 99}, force=True))
        rotated = self.debug_log_file.with_name(f"{self.debug_log_file.name}.1")
        self.assertTrue(rotated.is_file())
        self.assertGreater(rotated.stat().st_size, 2 * 1024 * 1024)
        self.assertLess(self.debug_log_file.stat().st_size, 1024)

        # 2) import-logs CLI recovers timed-out logs via delegate_end metadata
        logs_dir = self.root / "hist_logs"
        logs_dir.mkdir()
        log_item = logs_dir / "dsh_20261205_120000_000001_999.jsonl"
        log_item.write_text(
            "\n".join(
                [
                    json.dumps({"type": "delegate_meta", "workdir": str(self.workdir), "task_name": "t-hist", "role": "coder", "mode": "workspace-write"}),
                    json.dumps({"type": "session", "sessionId": "sid-hist-1"}),
                    json.dumps({"type": "status", "phase": "step_end", "usage": {"inputTokens": 400, "outputTokens": 100, "cacheReadTokens": 500, "totalTokens": 1000}}),
                    json.dumps({"type": "delegate_end", "exit_code": -1, "timeout_reason": "idle", "duration_sec": 61.5, "session_id": "sid-hist-1"}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        rc_imp, res_imp = self.run_cli(["import-logs", "--logs-dir", str(logs_dir)])
        self.assertEqual(rc_imp, 0)
        self.assertEqual(res_imp["imported"], 1)
        recs = load_usage_records()
        self.assertEqual(recs[-1]["status"], "timeout")
        self.assertEqual(recs[-1]["usage"]["effective_tokens"], 500)

    def test_prompt_readonly_and_cli_adapter_args(self) -> None:
        ro_prompt = build_prompt("检查架构", role_cfg={"instructions": "只读调研"}, mode="read-only")
        self.assertIn("[权限边界]", ro_prompt)
        self.assertIn("read-only", ro_prompt)
        rw_prompt = build_prompt("修改文件", role_cfg={"instructions": "编码"}, mode="workspace-write")
        self.assertNotIn("[权限边界]", rw_prompt)

        req_ro = ExecutionRequest(workdir=self.workdir, prompt="p", mode="read-only")
        cc_args = ClaudeCodeAdapter()._build_args("claude", req_ro, {"model": "claude-sonnet-4"})
        self.assertEqual(cc_args, ["claude", "-p", "--output-format", "json", "--model", "claude-sonnet-4", "--permission-mode", "plan"])

        cx_args = CodexCliAdapter()._build_args("codex", req_ro, {"model": "o4-mini"})
        self.assertEqual(cx_args, ["codex", "exec", "--json", "--sandbox", "read-only", "-m", "o4-mini", "-"])

        req_res = ExecutionRequest(workdir=self.workdir, prompt="p", mode="workspace-write", session_id="cx-9")
        cx_res_args = CodexCliAdapter()._build_args("codex", req_res, {"model": "o4-mini"})
        self.assertEqual(cx_res_args, ["codex", "exec", "resume", "cx-9", "--json", "-"])

    def test_ollama_local_free_pricing_and_safe_model_matching(self) -> None:
        cfg = load_pricing()
        models = cfg["models"]

        # Safe model matching: namespaced exact, boundary prefix, and NO short-prefix false match
        k_ns, _ = match_model_price("deepseek/deepseek-chat", models)
        self.assertEqual(k_ns, "deepseek-chat")
        k_mini, _ = match_model_price("gpt-4o-mini-2024-07-18", models)
        self.assertEqual(k_mini, "gpt-4o-mini")
        k_4o, _ = match_model_price("gpt-4o-2024-11-20", models)
        self.assertEqual(k_4o, "gpt-4o")
        k_short, _ = match_model_price("gpt", models)
        self.assertEqual(k_short, "_default")

        # Ollama provider detection & zero-cost accounting
        upsert_provider(
            "ollama",
            {
                "source": "preset",
                "vendor": "ollama",
                "model": "qwen2.5-coder:14b",
            },
        )
        ollama_cfg = load_providers()["providers"]["ollama"]
        self.assertTrue(is_local_free_provider(ollama_cfg, "ollama"))
        self.assertFalse(is_local_free_provider({"base_url": "http://127.0.0.1:8080/v1", "vendor": ""}, "local-openai"))

        zero_cost = calculate_cost(
            {"input_tokens": 500_000, "output_tokens": 200_000},
            model="qwen2.5-coder:14b",
            pricing_cfg=cfg,
            is_local_free=True,
        )
        self.assertEqual(zero_cost["pricing_model"], "local_free")
        self.assertEqual(zero_cost["total_cost_cny"], 0.0)
        self.assertEqual(zero_cost["total_cost_usd"], 0.0)

        # Ollama telemetry stays zero-cost & doctor reports api_key.source == "not_required"
        set_active_provider("ollama")
        rc_doc, doc = self.run_cli(["doctor"])
        self.assertEqual(rc_doc, 0)
        self.assertEqual(doc["api_key"]["source"], "not_required")
        append_usage_record(
            {
                "provider_id": "ollama",
                "model": "qwen2.5-coder:14b",
                "is_local_free": True,
                "status": "ok",
                "usage": {"input_tokens": 500_000, "output_tokens": 200_000},
            }
        )
        usage_after = summarize_usage(load_usage_records(), pricing_cfg=cfg)
        self.assertEqual(usage_after["today"]["cost_cny"], 0.0)
        self.assertEqual(usage_after["today"]["total_tokens"], 700_000)

    def test_jsonc_trailing_commas_doctor_parity_and_acp_export(self) -> None:
        sample_jsonc = '{\n  // comment\n  "arr": [1, 2,],\n  "obj": {"k": "a,b",},\n}\n'
        self.assertEqual(json.loads(strip_jsonc_comments(sample_jsonc)), {"arr": [1, 2], "obj": {"k": "a,b"}})

        rc_acp, exp_acp = self.run_cli(["export-mcp-config", "--host", "acp"])
        self.assertEqual(rc_acp, 0)
        self.assertEqual(exp_acp["host"], "acp")
        self.assertIn("agent_servers", exp_acp["config"])

        # Doctor respects active daily_limit_mode=tokens + effective_tokens (cache reads do not trigger limit)
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        save_policy({**load_policy(), "daily_limit_mode": "tokens", "daily_token_limit": 1000, "daily_cost_limit_cny": 0.01})
        append_usage_record(
            {
                "model": "deepseek-flash",
                "status": "ok",
                "usage": {"input_tokens": 200, "output_tokens": 200, "cache_read_tokens": 50_000, "total_tokens": 50_400},
            }
        )
        rc_ok, doc_ok = self.run_cli(["doctor"])
        self.assertEqual(rc_ok, 0)
        self.assertTrue(doc_ok["ready"])
        self.assertEqual(doc_ok["remaining_quota"]["remaining_tokens"], 600)

        append_usage_record(
            {
                "model": "deepseek-flash",
                "status": "ok",
                "usage": {"input_tokens": 500, "output_tokens": 500, "total_tokens": 1000},
            }
        )
        rc_blk, doc_blk = self.run_cli(["doctor"])
        self.assertEqual(rc_blk, 1)
        self.assertFalse(doc_blk["ready"])
        self.assertEqual(doc_blk["policy_block"]["limit_type"], "daily_token_limit")

    def test_dry_run_and_batch_session_breaker_and_call_budget(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        clean_dir = self.root / "dry_clean_src"
        clean_dir.mkdir()
        rc_dry, res_dry = self.run_cli(
            ["run", "--workdir", str(clean_dir), "--task-name", "dry-t1", "--role", "researcher", "--task", "预检", "--dry-run"]
        )
        self.assertEqual(rc_dry, 0)
        self.assertTrue(res_dry["dry_run"])
        self.assertTrue(res_dry["ready"])
        self.assertTrue(res_dry["policy_passed"])
        self.assertEqual(list(clean_dir.iterdir()), [])
        self.assertEqual(load_usage_records(), [])

        # Batch --dry-run validates multiple tasks without executing
        spec_dry = self.root / "batch_dry.json"
        spec_dry.write_text(
            json.dumps(
                [
                    {"task_name": "d1", "role": "researcher", "mode": "read-only", "workdir": str(clean_dir), "task": "A"},
                    {"task_name": "d2", "role": "researcher", "mode": "read-only", "workdir": str(clean_dir), "task": "B"},
                ]
            ),
            encoding="utf-8",
        )
        rc_bdry, res_bdry = self.run_cli(["batch", "--spec", str(spec_dry), "--dry-run"])
        self.assertEqual(rc_bdry, 0)
        self.assertTrue(res_bdry["dry_run"])
        self.assertEqual(res_bdry["total"], 2)
        self.assertEqual(load_usage_records(), [])

        # Batch enforces daily_call_limit budget cleanly (2 slots left for 3 tasks -> 2 run, 1 skipped)
        save_policy({**load_policy(), "daily_call_limit": 2, "daily_cost_limit_cny": 0.0, "daily_token_limit": 0})
        spec_budget = self.root / "batch_budget.json"
        spec_budget.write_text(
            json.dumps(
                [
                    {"task_name": "b1", "role": "researcher", "mode": "read-only", "workdir": str(clean_dir), "task": "1"},
                    {"task_name": "b2", "role": "researcher", "mode": "read-only", "workdir": str(clean_dir), "task": "2"},
                    {"task_name": "b3", "role": "researcher", "mode": "read-only", "workdir": str(clean_dir), "task": "3"},
                ]
            ),
            encoding="utf-8",
        )
        rc_bgt, res_bgt = self.run_cli(["batch", "--spec", str(spec_budget), "--max-workers", "1"])
        self.assertEqual(rc_bgt, 1)
        self.assertEqual(res_bgt["succeeded"], 2)
        self.assertEqual(res_bgt["skipped"], 1)
        self.assertTrue(res_bgt["aborted_early"])
        self.assertEqual(res_bgt["results"][2]["error_code"], "POLICY_DAILY_LIMIT_EXCEEDED")

        # Batch session-breaker short-circuit on MISSING_CREDENTIAL stops remaining queued tasks
        self.telemetry_file.unlink(missing_ok=True)
        save_policy({**load_policy(), "daily_call_limit": 100})
        os.environ["MOCK_SCENARIO"] = "missing_credential"
        try:
            rc_brk, res_brk = self.run_cli(["batch", "--spec", str(spec_budget), "--max-workers", "1"])
        finally:
            os.environ.pop("MOCK_SCENARIO", None)
        self.assertEqual(rc_brk, 1)
        self.assertTrue(res_brk["aborted_early"])
        self.assertEqual(res_brk["failed"], 1)
        self.assertEqual(res_brk["skipped"], 2)
        self.assertEqual(res_brk["results"][0]["error_code"], "MISSING_CREDENTIAL")
        self.assertEqual(res_brk["results"][1]["error_code"], "BATCH_ABORTED_BY_SESSION_BREAKER")

    def test_cli_adapter_streaming_logs_and_generic_import_logs(self) -> None:
        hang_cli = self.root / "hang_cli_mock.py"
        hang_cli.write_text(
            'import json, sys, time\n'
            '_ = sys.stdin.read()\n'
            'print(json.dumps({"type": "session", "session_id": "cli-sid-early"}), flush=True)\n'
            'print(json.dumps({"type": "status", "phase": "step_end", "usage": {"input_tokens": 120, "output_tokens": 30}}), flush=True)\n'
            'time.sleep(3.0)\n',
            encoding="utf-8",
        )
        upsert_provider(
            "stream-cli",
            {
                "label": "Stream CLI",
                "adapter": "generic_cli",
                "model": "deepseek-chat",
                "command": sys.executable,
                "args_template": [str(hang_cli)],
                "api_key_env": "",
            },
        )
        save_policy({**load_policy(), "idle_timeout_sec": 1})
        state_file = self.workdir / ".zero-g-state.json"
        rc_idle, res_idle = self.run_cli(
            [
                "run",
                "--provider",
                "stream-cli",
                "--workdir",
                str(self.workdir),
                "--task-name",
                "cli-stream-task",
                "--state-file",
                str(state_file),
                "--task",
                "模拟 CLI 流式日志与超时",
            ]
        )
        self.assertEqual(rc_idle, 1)
        self.assertEqual(res_idle["status"], "timeout")
        self.assertEqual(res_idle["session_id"], "cli-sid-early")
        self.assertEqual(TaskStateStore(state_file).get("cli-stream-task")["session_id"], "cli-sid-early")
        log_path = Path(res_idle["log_file"])
        self.assertTrue(log_path.is_file())
        log_txt = log_path.read_text(encoding="utf-8")
        self.assertIn("cli-sid-early", log_txt)
        self.assertIn("delegate_end", log_txt)

        # Re-importing the generic_cli log into an empty telemetry file works identically to dsh_*.jsonl
        self.telemetry_file.unlink(missing_ok=True)
        rc_imp, res_imp = self.run_cli(["import-logs", "--logs-dir", str(log_path.parent)])
        self.assertEqual(rc_imp, 0)
        self.assertEqual(res_imp["imported"], 1)
        recs = load_usage_records()
        self.assertEqual(recs[0]["provider_id"], "generic_cli")
        self.assertEqual(recs[0]["model"], "deepseek-chat")
        self.assertEqual(recs[0]["status"], "timeout")
        self.assertEqual(recs[0]["usage"]["effective_tokens"], 150)

    def test_usage_breakdowns_match_period_across_year_boundary(self) -> None:
        # Friday 2027-01-01 and Monday 2026-12-28 share ISO week 53.
        for idx, day in enumerate(("2026-12-27", "2026-12-28", "2027-01-01", "2027-01-04")):
            append_usage_record({
                "timestamp": day + "T15:00:00+00:00",
                "provider_id": f"p{idx}", "conversation_id": f"c{idx}", "status": "ok",
                "usage": {"input_tokens": 1000 * (idx + 1)},
            })
        for period, ids in (("today", {2}), ("this_week", {1, 2}), ("this_month", {2, 3}),
                            ("all_time", {0, 1, 2, 3}), ("today", {2})):
            data = load_usage_summary(today="2027-01-01", period=period, recent_limit=0)
            self.assertEqual(data[period]["calls"], len(ids))
            self.assertEqual({p["provider_id"] for p in data["by_provider"]}, {f"p{i}" for i in ids})
            self.assertEqual({c["conversation_id"] for c in data["by_conversation"]}, {f"c{i}" for i in ids})
        # Check the MCP tool actually passes the requested period through.
        with patch("zero_g_offload.telemetry.date", wraps=date) as date_mock:
            date_mock.today.return_value = date(2027, 1, 2)
            empty = get_usage_summary("today").structuredContent
        self.assertEqual(empty["summary"]["calls"], 0)
        self.assertEqual(empty["by_provider"], [])
        self.assertEqual(empty["top_conversations"], [])
        self.assertEqual(len(get_usage_summary("all_time").structuredContent["by_provider"]), 4)

    def test_llm_visible_mcp_tools(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        append_usage_record(
            {
                "provider_id": "deepseek-harness",
                "model": "deepseek-flash",
                "status": "ok",
                "usage": {"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500},
            }
        )
        res_st = get_offload_status()
        self.assertFalse(res_st.isError)
        self.assertTrue(res_st.structuredContent["ready"])
        self.assertFalse(res_st.structuredContent["blocked"])
        self.assertIn("remaining_quota", res_st.structuredContent)
        self.assertNotIn("vendor_presets", res_st.structuredContent)

        # Checking a denied mode surfaces blocked=True cleanly
        save_policy({**load_policy(), "permission_mode": "read-only"})
        res_denied = get_offload_status(mode="workspace-write")
        self.assertFalse(res_denied.isError)
        self.assertTrue(res_denied.structuredContent["blocked"])
        self.assertEqual(res_denied.structuredContent["policy_block"]["error_code"], "POLICY_MODE_DENIED")

        # get_usage_summary supports valid periods & rejects invalid period
        res_u = get_usage_summary(period="today", top_conversations=3)
        self.assertFalse(res_u.isError)
        self.assertEqual(res_u.structuredContent["period"], "today")
        self.assertEqual(res_u.structuredContent["summary"]["calls"], 1)

        res_bad = get_usage_summary(period="invalid_period")
        self.assertTrue(res_bad.isError)

    def test_stateful_openai_compat_multiturn_and_system_prompt(self) -> None:
        captured_requests: list[dict] = []

        class _CaptureHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                req_body = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_requests.append(req_body)
                turn_no = len(captured_requests)
                payload = {
                    "id": f"chatcmpl-{turn_no}",
                    "choices": [{"message": {"role": "assistant", "content": f"第{turn_no}轮回复"}}],
                    "usage": {
                        "prompt_tokens": 100 * turn_no,
                        "completion_tokens": 40,
                        "total_tokens": 100 * turn_no + 40,
                        "prompt_tokens_details": {"cached_tokens": 20},
                    },
                }
                encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format, *args):  # noqa: A002, D401
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), _CaptureHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            upsert_provider(
                "chat-oai",
                {
                    "label": "Stateful OAI",
                    "adapter": "openai_compat",
                    "model": "gpt-4o-mini",
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "api_key_env": "",
                },
            )
            ro_src = self.root / "oai_ro_src"
            ro_src.mkdir()
            ro_logs = self.root / "oai_ro_logs"
            rc1, r1 = self.run_cli(
                [
                    "run",
                    "--provider",
                    "chat-oai",
                    "--workdir",
                    str(ro_src),
                    "--task-name",
                    "oai-multi",
                    "--role",
                    "researcher",
                    "--mode",
                    "read-only",
                    "--log-dir",
                    str(ro_logs),
                    "--task",
                    "第一轮提问",
                ]
            )
            self.assertEqual(rc1, 0)
            self.assertEqual(list(ro_src.iterdir()), [])
            self.assertEqual(captured_requests[0]["messages"][0]["role"], "system")
            self.assertIn("[权限边界]", captured_requests[0]["messages"][0]["content"])
            self.assertEqual(captured_requests[0]["messages"][1], {"role": "user", "content": "第一轮提问"})

            rc2, r2 = self.run_cli(
                [
                    "resume",
                    "--provider",
                    "chat-oai",
                    "--workdir",
                    str(ro_src),
                    "--task-name",
                    "oai-multi",
                    "--log-dir",
                    str(ro_logs),
                    "--task",
                    "第二轮追问",
                ]
            )
            self.assertEqual(rc2, 0)
            self.assertEqual(r2["session_id"], r1["session_id"])
            self.assertEqual(r2["turns"], 2)
            msgs_t2 = captured_requests[1]["messages"]
            self.assertEqual([m["role"] for m in msgs_t2], ["system", "user", "assistant", "user"])
            self.assertEqual(msgs_t2[2]["content"], "第1轮回复")
            self.assertEqual(msgs_t2[3]["content"], "第二轮追问")
            self.assertEqual(list(ro_src.iterdir()), [])

            # Re-importing openai_*.jsonl parses http_response usage accurately
            self.telemetry_file.unlink(missing_ok=True)
            rc_imp, res_imp = self.run_cli(["import-logs", "--logs-dir", str(ro_logs)])
            self.assertEqual(rc_imp, 0)
            self.assertEqual(res_imp["imported"], 2)
            imported = load_usage_records()
            self.assertEqual(imported[0]["usage"]["cache_read_tokens"], 20)
            self.assertEqual(imported[0]["usage"]["input_tokens"], 80)
        finally:
            server.shutdown()
            server.server_close()

    def test_provider_failover_on_unreachable_and_no_resume_failover(self) -> None:
        class _Fail503Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":"overloaded"}')

            def log_message(self, format, *args):  # noqa: A002, D401
                return

        bad_server = http.server.HTTPServer(("127.0.0.1", 0), _Fail503Handler)
        bad_port = bad_server.server_address[1]
        t_bad = threading.Thread(target=bad_server.serve_forever, daemon=True)
        t_bad.start()
        try:
            self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
            upsert_provider(
                "primary-503",
                {
                    "label": "Flaky HTTP",
                    "adapter": "openai_compat",
                    "model": "gpt-4o-mini",
                    "base_url": f"http://127.0.0.1:{bad_port}/v1",
                    "api_key_env": "",
                },
            )
            res_fb_mcp = app_set_fallback_provider("deepseek-harness")
            self.assertFalse(res_fb_mcp.isError)
            self.assertEqual(res_fb_mcp.structuredContent["fallback_provider"], "deepseek-harness")
            self.assertEqual(get_fallback_provider()[0], "deepseek-harness")

            # Non-resume run fails over cleanly to fallback_provider
            rc_fo, res_fo = self.run_cli(
                ["run", "--provider", "primary-503", "--workdir", str(self.workdir), "--task", "触发故障转移"]
            )
            self.assertEqual(rc_fo, 0)
            self.assertEqual(res_fo["provider_id"], "deepseek-harness")
            self.assertEqual(res_fo["failover_from"], "primary-503")
            recs = load_usage_records()
            self.assertEqual(recs[-1]["failover_from"], "primary-503")

            # Resume run must NOT silently fail over across providers
            rc_res, res_res = self.run_cli(
                [
                    "resume",
                    "--provider",
                    "primary-503",
                    "--session-id",
                    "oa-existing-1",
                    "--workdir",
                    str(self.workdir),
                    "--task",
                    "续接不应跨供应商转移",
                ]
            )
            self.assertEqual(rc_res, 1)
            self.assertEqual(res_res["error_code"], "HTTP_503")
            self.assertNotIn("failover_from", res_res)

            # Deleting fallback provider automatically clears fallback_provider
            set_active_provider("deepseek-harness")
            set_fallback_provider("primary-503")
            delete_provider("primary-503")
            self.assertIsNone(get_fallback_provider())
        finally:
            bad_server.shutdown()
            bad_server.server_close()

    def test_pricing_default_models_backfill_and_efficiency_metrics(self) -> None:
        # Simulate an older pricing.json missing newly shipped presets while customizing gpt-4o-mini
        old_pricing = {
            "display_currency": "CNY",
            "usd_to_cny": 6.7,
            "models": {
                "gpt-4o-mini": {
                    "currency": "USD",
                    "input_per_1m": 0.99,
                    "cache_read_per_1m": 0.01,
                    "cache_write_per_1m": 0.0,
                    "output_per_1m": 1.99,
                },
                "_default": {
                    "currency": "USD",
                    "input_per_1m": 0.30,
                    "cache_read_per_1m": 0.03,
                    "cache_write_per_1m": 0.0,
                    "output_per_1m": 1.20,
                },
            },
        }
        self.pricing_file.write_text(json.dumps(old_pricing), encoding="utf-8")
        loaded = load_pricing()
        self.assertIn("kimi-k2", loaded["models"])
        self.assertIn("deepseek-v3", loaded["models"])
        self.assertIn("doubao-1-5-pro", loaded["models"])
        self.assertEqual(loaded["models"]["gpt-4o-mini"]["input_per_1m"], 0.99)

        # Telemetry cache_hit_rate_pct, success_rate_pct, avg_duration_sec
        append_usage_record(
            {
                "timestamp": "2026-12-19T10:00:00+08:00",
                "status": "ok",
                "duration_sec": 4.0,
                "usage": {"input_tokens": 200, "cache_read_tokens": 800, "output_tokens": 100},
            }
        )
        append_usage_record(
            {
                "timestamp": "2026-12-19T10:05:00+08:00",
                "status": "error",
                "duration_sec": 2.0,
                "usage": {"input_tokens": 200, "cache_read_tokens": 0, "output_tokens": 50},
            }
        )
        summary = summarize_usage(load_usage_records(), today="2026-12-19")
        today_b = summary["today"]
        self.assertEqual(today_b["cache_hit_rate_pct"], 66.7)
        self.assertEqual(today_b["success_rate_pct"], 50.0)
        self.assertEqual(today_b["avg_duration_sec"], 3.0)

    def test_gc_command_and_log_dir_auto_gitignore(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        rc, res = self.run_cli(
            ["run", "--workdir", str(self.workdir), "--task-name", "fresh-task", "--task", "生成日志"]
        )
        self.assertEqual(rc, 0)
        log_dir = self.workdir / ".zero-g-logs"
        self.assertTrue((log_dir / ".gitignore").is_file())
        self.assertEqual((log_dir / ".gitignore").read_text(encoding="utf-8").strip(), "*")

        # Create aged log, aged session JSON, and aged state entry
        old_ts = 946684800  # 2000-01-01
        old_log = log_dir / "dsh_20000101_000000_000001_1.jsonl"
        old_log.write_text('{"type":"delegate_meta"}\n', encoding="utf-8")
        os.utime(old_log, (old_ts, old_ts))

        sess_dir = log_dir / "sessions"
        sess_dir.mkdir(exist_ok=True)
        old_sess = sess_dir / "oa-old.json"
        old_sess.write_text('{"messages":[]}\n', encoding="utf-8")
        os.utime(old_sess, (old_ts, old_ts))

        state_file = self.workdir / ".zero-g-state.json"
        state_data = json.loads(state_file.read_text(encoding="utf-8"))
        state_data["tasks"]["stale-task"] = {
            "session_id": "s-old",
            "role": "coder",
            "mode": "workspace-write",
            "turns": 1,
            "status": "ok",
            "last_log": str(old_log),
            "updated_at": "2000-01-01T00:00:00+08:00",
        }
        state_file.write_text(json.dumps(state_data), encoding="utf-8")
        before_usage = self.telemetry_file.read_text(encoding="utf-8")

        rc_dry, res_dry = self.run_cli(["gc", "--workdir", str(self.workdir), "--max-age-days", "7", "--dry-run"])
        self.assertEqual(rc_dry, 0)
        self.assertTrue(res_dry["dry_run"])
        self.assertEqual(res_dry["deleted_files"], 2)
        self.assertEqual(res_dry["pruned_tasks"], 1)
        self.assertTrue(old_log.is_file())

        rc_gc, res_gc = self.run_cli(["gc", "--workdir", str(self.workdir), "--max-age-days", "7"])
        self.assertEqual(rc_gc, 0)
        self.assertFalse(res_gc["dry_run"])
        self.assertEqual(res_gc["deleted_files"], 2)
        self.assertEqual(res_gc["pruned_tasks"], 1)
        self.assertFalse(old_log.exists())
        self.assertFalse(old_sess.exists())
        self.assertTrue(Path(res["log_file"]).is_file())
        after_tasks = TaskStateStore(state_file).list_tasks()
        self.assertIn("fresh-task", after_tasks)
        self.assertNotIn("stale-task", after_tasks)
        self.assertEqual(self.telemetry_file.read_text(encoding="utf-8"), before_usage)

    def test_acp_persistent_sessions_turn_limits_and_preflight(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        d1 = AcpDispatcher()
        init = d1.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertTrue(init["result"]["agentCapabilities"]["loadSession"])
        self.assertIn("session/load", init["result"]["supportedMethods"])
        self.assertIn("session/cancel", init["result"]["supportedMethods"])
        self.assertIn("zero_g/providers", init["result"]["supportedMethods"])
        self.assertIn("zero_g/preflight", init["result"]["supportedMethods"])

        new_r = d1.handle_request({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(self.workdir)}})
        sid = new_r["result"]["sessionId"]

        # Fresh dispatcher reloads persisted session from disk
        d2 = AcpDispatcher()
        load_r = d2.handle_request({"jsonrpc": "2.0", "id": 3, "method": "session/load", "params": {"sessionId": sid}})
        self.assertEqual(load_r["result"]["sessionId"], sid)

        prov_r = d2.handle_request({"jsonrpc": "2.0", "id": 4, "method": "zero_g/providers", "params": {}})
        self.assertEqual(prov_r["result"]["active_provider"], "deepseek-harness")
        self.assertIn("fallback_provider", prov_r["result"])

        pre_r = d2.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "zero_g/preflight",
                "params": {"sessionId": sid, "role": "researcher", "prompt": "预检内容"},
            }
        )
        self.assertTrue(pre_r["result"]["dry_run"])
        self.assertTrue(pre_r["result"]["ready"])
        self.assertGreater(pre_r["result"]["estimated_prompt_tokens"], 0)

        cancel_r = d2.handle_request({"jsonrpc": "2.0", "id": 6, "method": "session/cancel", "params": {"sessionId": sid}})
        self.assertTrue(cancel_r["result"]["cancelled"])

        # ACP enforces max_turns_per_task identically to CLI
        save_policy({**load_policy(), "max_turns_per_task": 1})
        p1 = d2.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "session/prompt",
                "params": {"sessionId": sid, "role": "researcher", "log_dir": str(self.root / "acp_t_logs"), "prompt": "第一轮"},
            }
        )
        self.assertEqual(p1["result"]["stopReason"], "end_turn")
        p2 = d2.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "session/prompt",
                "params": {"sessionId": sid, "role": "researcher", "log_dir": str(self.root / "acp_t_logs"), "prompt": "第二轮应被拦截"},
            }
        )
        self.assertEqual(p2["result"]["stopReason"], "refusal")
        self.assertEqual(p2["result"]["error"], "POLICY_MAX_TURNS_EXCEEDED")

    def test_debug_log_extra_key_redaction_and_runner_cache_write_tokens(self) -> None:
        sanitized = sanitize_debug_data(
            {
                "note": "anthropic sk-ant-api03-abcdefghijkl groq gsk_1234567890abcdef xai xai-1234567890abcdef",
                "effective_tokens": 55,
            }
        )
        self.assertEqual(sanitized["effective_tokens"], 55)
        self.assertNotIn("sk-ant-api03-abcdefghijkl", sanitized["note"])
        self.assertNotIn("gsk_1234567890abcdef", sanitized["note"])
        self.assertNotIn("xai-1234567890abcdef", sanitized["note"])
        self.assertEqual(sanitized["note"].count("***REDACTED***"), 3)

        ndjson = "\n".join(
            [
                json.dumps({"type": "session", "sessionId": "sid-cw-1"}),
                json.dumps(
                    {
                        "type": "status",
                        "phase": "step_end",
                        "usage": {
                            "inputTokens": 100,
                            "outputTokens": 50,
                            "cacheReadTokens": 200,
                            "cacheWriteTokens": 75,
                            "totalTokens": 425,
                        },
                    }
                ),
            ]
        )
        parsed = parse_ndjson_events(ndjson)
        self.assertEqual(parsed["usage"]["cache_write_tokens"], 75)
        self.assertEqual(parsed["usage"]["effective_tokens"], 150)

    def test_openai_compat_agentic_tool_loop_and_sandbox_boundaries(self) -> None:
        ws = self.root / "agent_ws"
        ws.mkdir()
        (ws / "hello.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
        (ws / ".env").write_text("DEEPSEEK_API_KEY=sk-never-read-this\n", encoding="utf-8")

        # Direct sandbox checks: .env blocked, .. traversal blocked, read-only write blocked
        ro_ctx = SandboxContext(ws, mode="read-only")
        self.assertIn("禁止访问敏感密钥文件", execute_sandbox_tool(ro_ctx, "read_file", {"path": ".env"}))
        self.assertIn("路径越界", execute_sandbox_tool(ro_ctx, "read_file", {"path": "../policy.json"}))
        self.assertIn("read-only", execute_sandbox_tool(ro_ctx, "write_file", {"path": "x.txt", "content": "no"}))
        self.assertIn("read-only", execute_sandbox_tool(ro_ctx, "run_command", {"command": "echo hi"}))

        requests_seen: list[dict] = []

        class _ToolLoopHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                requests_seen.append(body)
                step = len(requests_seen)
                if step == 1:
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "tc-1", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}},
                            {"id": "tc-2", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"hello.txt"}'}},
                            {"id": "tc-3", "type": "function", "function": {"name": "grep_search", "arguments": '{"pattern":"beta"}'}},
                            {"id": "tc-4", "type": "function", "function": {"name": "write_file", "arguments": '{"path":"out.txt","content":"old val"}'}},
                        ],
                    }
                elif step == 2:
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "tc-5", "type": "function", "function": {"name": "replace_in_file", "arguments": '{"path":"out.txt","target":"old val","replacement":"new val"}'}},
                        ],
                    }
                else:
                    msg = {"role": "assistant", "content": "已完成文件读取与修改"}
                payload = {
                    "id": f"chatcmpl-tool-{step}",
                    "choices": [{"message": msg}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125},
                }
                encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format, *args):  # noqa: A002, D401
                return

        class _NoTools400Handler(http.server.BaseHTTPRequestHandler):
            calls = 0

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                type(self).calls += 1
                if "tools" in body:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error":"tools not supported"}')
                    return
                encoded = json.dumps(
                    {
                        "id": "chatcmpl-notools",
                        "choices": [{"message": {"role": "assistant", "content": "纯文本回退成功"}}],
                        "usage": {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40},
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format, *args):  # noqa: A002, D401
                return

        srv_tools = http.server.HTTPServer(("127.0.0.1", 0), _ToolLoopHandler)
        t_tools = threading.Thread(target=srv_tools.serve_forever, daemon=True)
        t_tools.start()
        srv_notools = http.server.HTTPServer(("127.0.0.1", 0), _NoTools400Handler)
        t_notools = threading.Thread(target=srv_notools.serve_forever, daemon=True)
        t_notools.start()
        try:
            upsert_provider(
                "tool-oai",
                {
                    "label": "Tool OAI",
                    "adapter": "openai_compat",
                    "model": "gpt-4o-mini",
                    "base_url": f"http://127.0.0.1:{srv_tools.server_address[1]}/v1",
                    "api_key_env": "",
                },
            )
            rc, res = self.run_cli(
                ["run", "--provider", "tool-oai", "--workdir", str(ws), "--role", "coder", "--task", "读取并修改 out.txt"]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(res["steps"], 3)
            self.assertEqual(res["usage"]["input_tokens"], 300)
            self.assertEqual(res["usage"]["output_tokens"], 75)
            self.assertEqual((ws / "out.txt").read_text(encoding="utf-8"), "new val")
            self.assertIn("已完成文件读取与修改", res["final_message"])

            # Check tool_messages sent in step 2 contain grep & read outputs
            tool_msgs_s2 = [m for m in requests_seen[1]["messages"] if m.get("role") == "tool"]
            self.assertEqual(len(tool_msgs_s2), 4)
            self.assertIn("hello.txt", tool_msgs_s2[0]["content"])
            self.assertIn("beta", tool_msgs_s2[1]["content"])
            self.assertIn("hello.txt:2: beta", tool_msgs_s2[2]["content"])

            # Auto-fallback when endpoint returns HTTP 400 on tools
            upsert_provider(
                "notools-oai",
                {
                    "label": "NoTools OAI",
                    "adapter": "openai_compat",
                    "model": "gpt-4o-mini",
                    "base_url": f"http://127.0.0.1:{srv_notools.server_address[1]}/v1",
                    "api_key_env": "",
                },
            )
            rc_fb, res_fb = self.run_cli(
                ["run", "--provider", "notools-oai", "--workdir", str(ws), "--task", "测试无工具回退"]
            )
            self.assertEqual(rc_fb, 0)
            self.assertIn("纯文本回退成功", res_fb["final_message"])
            self.assertEqual(_NoTools400Handler.calls, 2)
        finally:
            srv_tools.shutdown()
            srv_tools.server_close()
            srv_notools.shutdown()
            srv_notools.server_close()

    def test_role_provider_routing_and_cli_ops_commands(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        upsert_provider("ollama", {"source": "preset", "vendor": "ollama", "model": "qwen2.5-coder:14b"})

        # CLI providers management: activate, fallback, bind-role
        rc_p, res_p = self.run_cli(
            [
                "providers",
                "--activate",
                "deepseek-harness",
                "--set-fallback",
                "ollama",
                "--bind-role",
                "researcher=ollama",
            ]
        )
        self.assertEqual(rc_p, 0)
        self.assertEqual(res_p["active_provider"], "deepseek-harness")
        self.assertEqual(res_p["fallback_provider"], "ollama")
        self.assertEqual(res_p["role_providers"]["researcher"], "ollama")

        # Role resolution routes researcher -> ollama, coder -> deepseek-harness
        self.assertEqual(get_provider(role="researcher")[0], "ollama")
        self.assertEqual(get_provider(role="coder")[0], "deepseek-harness")

        rc_dry_res, res_dry_res = self.run_cli(
            ["run", "--workdir", str(self.workdir), "--role", "researcher", "--task", "调研", "--dry-run"]
        )
        self.assertEqual(rc_dry_res, 0)
        self.assertEqual(res_dry_res["provider_id"], "ollama")
        self.assertTrue(res_dry_res["is_local_free"])

        rc_dry_cod, res_dry_cod = self.run_cli(
            ["run", "--workdir", str(self.workdir), "--role", "coder", "--task", "编码", "--dry-run"]
        )
        self.assertEqual(rc_dry_cod, 0)
        self.assertEqual(res_dry_cod["provider_id"], "deepseek-harness")

        # CLI policy subcommand
        rc_pol, res_pol = self.run_cli(
            ["policy", "--preset", "conservative", "--limit-mode", "tokens", "--daily-tokens", "500000"]
        )
        self.assertEqual(rc_pol, 0)
        self.assertEqual(res_pol["policy"]["daily_limit_mode"], "tokens")
        self.assertEqual(res_pol["policy"]["daily_token_limit"], 500000)

        # CLI pricing --set-model
        rc_pr, res_pr = self.run_cli(
            ["pricing", "--set-model", "my-priv-model", "--input-price", "0.5", "--output-price", "2.0", "--currency", "USD"]
        )
        self.assertEqual(rc_pr, 0)
        self.assertEqual(res_pr["models"]["my-priv-model"]["input_per_1m"], 0.5)
        self.assertEqual(res_pr["models"]["my-priv-model"]["output_per_1m"], 2.0)

        # MCP app_set_role_provider & app_upsert_provider(model_price=...) & app_open_run_log security gate
        r_rp = app_set_role_provider("tester", "ollama")
        self.assertFalse(r_rp.isError)
        self.assertEqual(r_rp.structuredContent["role_providers"]["tester"], "ollama")

        r_up = app_upsert_provider(
            "priv-api",
            {
                "source": "custom",
                "label": "Priv",
                "adapter": "openai_compat",
                "model": "priv-v1",
                "base_url": "https://example.com/v1",
            },
            model_price={"currency": "USD", "input_per_1m": 0.4, "cache_read_per_1m": 0.04, "output_per_1m": 1.6},
        )
        self.assertFalse(r_up.isError)
        self.assertEqual(load_pricing()["models"]["priv-v1"]["output_per_1m"], 1.6)

        # Unregistered arbitrary file must be refused by app_open_run_log
        r_bad_log = app_open_run_log(str(self.env_file))
        self.assertTrue(r_bad_log.isError)

        # Deleting a role-bound provider cleans up role_providers automatically
        set_role_provider("tester", "priv-api")
        delete_provider("priv-api")
        self.assertNotIn("tester", load_providers().get("role_providers", {}))

    def test_usage_summary_cache_tracks_ledger_day_prices_and_detail_level(self) -> None:
        day = "2026-12-31"
        cfg = load_pricing()
        cfg["usd_to_cny"] = 7.0
        append_usage_record({
            "date": day, "model": "gpt-4o-mini", "usage": {"input_tokens": 1_000_000}, "status": "ok",
        })
        with patch("zero_g_offload.telemetry.calculate_cost", wraps=calculate_cost) as price:
            first = load_usage_summary(today=day, pricing_cfg=cfg)
            first["today"]["calls"] = 900
            first["by_conversation"][0]["calls"] = 900
            first["by_provider"].clear()
            first["recent"][0]["usage"]["input_tokens"] = 0
            again = load_usage_summary(today=day, pricing_cfg=cfg)
            price.assert_called_once()
        self.assertEqual(again["today"]["calls"], 1)
        self.assertEqual(again["by_conversation"][0]["calls"], 1)
        self.assertEqual(again["by_provider"][0]["calls"], 1)
        self.assertEqual(again["recent"][0]["usage"]["input_tokens"], 1_000_000)
        self.assertEqual(again["today"]["cost_cny"], 1.05)
        cfg["usd_to_cny"] = 8.0
        self.assertEqual(load_usage_summary(today=day, pricing_cfg=cfg)["today"]["cost_cny"], 1.2)
        self.assertFalse(load_usage_summary(today=day, pricing_cfg=cfg, recent_limit=0)["recent"])
        self.assertEqual(load_usage_summary(today="2027-01-01", pricing_cfg=cfg)["today"]["calls"], 0)

        # A reader can observe only the first part of a JSONL append, even mid-character.
        raw = (json.dumps({
            "timestamp": day + "T22:00:00", "provider_id": "ollama-test", "conversation_label": "本地",
            "usage": {"input_tokens": 1_000_000}, "status": "timeout",
        }, ensure_ascii=False) + "\n").encode("utf-8")
        split = raw.index("本".encode()) + 1
        with self.telemetry_file.open("ab") as fh:
            fh.write(raw[:split])
        self.assertEqual(load_usage_summary(today=day, pricing_cfg=cfg)["all_time"]["calls"], 1)
        with self.telemetry_file.open("ab") as fh:
            fh.write(raw[split:])
        summary = load_usage_summary(today=day, pricing_cfg=cfg)
        self.assertEqual(summary["today"]["calls"], 2)
        self.assertEqual(summary["today"]["cost_cny"], 1.2)
        self.assertEqual(summary["today"], load_today_usage(today=day, pricing_cfg=cfg))
        # Rewriting earlier rows and adding a new one can preserve the first 128 bytes.
        previous = self.telemetry_file.read_bytes()
        replaced = previous.removesuffix(raw) + raw.replace(b"1000000", b"2000000")
        self.telemetry_file.write_bytes(replaced + raw)
        changed = load_usage_summary(today=day, pricing_cfg=cfg)
        self.assertEqual(changed["today"]["calls"], 3)
        self.assertEqual(changed["today"]["input_tokens"], 4_000_000)
        self.telemetry_file.write_bytes(b"")
        self.assertEqual(load_usage_summary(today=day, pricing_cfg=cfg)["all_time"]["calls"], 0)

    def test_telemetry_incremental_cache_and_batch_cost_breaker(self) -> None:
        # 1) Incremental cache hit, append, and overwrite correctness
        append_usage_record(
            {
                "timestamp": "2026-12-19T12:00:00+08:00",
                "model": "deepseek-flash",
                "status": "ok",
                "usage": {"input_tokens": 100, "output_tokens": 50},
            }
        )
        first = load_usage_records()
        self.assertEqual(len(first), 1)
        # Mutating returned copy must not corrupt cache
        first[0]["usage"]["input_tokens"] = 999999
        second = load_usage_records()
        self.assertEqual(second[0]["usage"]["input_tokens"], 100)

        append_usage_record(
            {
                "timestamp": "2026-12-19T12:01:00+08:00",
                "model": "deepseek-chat",
                "status": "ok",
                "usage": {"input_tokens": 200, "output_tokens": 80},
            }
        )
        third = load_usage_records()
        self.assertEqual(len(third), 2)
        self.assertEqual(third[1]["model"], "deepseek-chat")

        # Overwrite entire file with a single different record
        self.telemetry_file.write_text(
            json.dumps(
                {
                    "timestamp": "2026-12-19T12:05:00+08:00",
                    "model": "o4-mini",
                    "status": "ok",
                    "usage": {"input_tokens": 50, "output_tokens": 25},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        fourth = load_usage_records()
        self.assertEqual(len(fourth), 1)
        self.assertEqual(fourth[0]["model"], "o4-mini")

        # 2) Live batch cost breaker stops queued tasks once cumulative cost crosses daily_cost_limit_cny
        self.telemetry_file.unlink(missing_ok=True)
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        # Each mock_dsh ok run: 1000 in + 2000 out + 5000 cache_read on deepseek-flash (~0.0183 CNY)
        save_policy({**load_policy(), "daily_limit_mode": "cost", "daily_cost_limit_cny": 0.01, "daily_call_limit": 100})
        ro_dir = self.root / "cost_break_ro"
        ro_dir.mkdir()
        spec = self.root / "cost_break.json"
        spec.write_text(
            json.dumps(
                [
                    {"task_name": "c1", "role": "researcher", "mode": "read-only", "workdir": str(ro_dir), "task": "1"},
                    {"task_name": "c2", "role": "researcher", "mode": "read-only", "workdir": str(ro_dir), "task": "2"},
                    {"task_name": "c3", "role": "researcher", "mode": "read-only", "workdir": str(ro_dir), "task": "3"},
                ]
            ),
            encoding="utf-8",
        )
        rc_cb, res_cb = self.run_cli(["batch", "--spec", str(spec), "--max-workers", "1"])
        self.assertEqual(rc_cb, 1)
        self.assertEqual(res_cb["succeeded"], 1)
        self.assertEqual(res_cb["skipped"], 2)
        self.assertTrue(res_cb["aborted_early"])
        self.assertIn("daily_cost_limit_cny", json.dumps(res_cb["results"][1]))

    def test_i18n_three_locales_key_and_placeholder_parity(self) -> None:
        import re

        locales_dir = PLUGIN_ROOT / "ui" / "src" / "i18n"
        data = {
            name: json.loads((locales_dir / f"{name}.json").read_text(encoding="utf-8"))
            for name in ("zh-CN", "zh-TW", "en-US")
        }
        base_keys = set(data["zh-CN"].keys())
        self.assertEqual(set(data["zh-TW"].keys()), base_keys)
        self.assertEqual(set(data["en-US"].keys()), base_keys)

        ph_re = re.compile(r"\{([a-zA-Z0-9_]+)\}")
        for key in base_keys:
            base_val = data["zh-CN"][key]
            if isinstance(base_val, str):
                base_ph = set(ph_re.findall(base_val))
                for lang in ("zh-TW", "en-US"):
                    other_val = data[lang][key]
                    self.assertIsInstance(other_val, str, f"{lang}.{key} type mismatch")
                    self.assertEqual(set(ph_re.findall(other_val)), base_ph, f"{lang}.{key} placeholder mismatch")

        for filename in ("plugin.json", "ui/package.json", "ui/package-lock.json"):
            self.assertEqual(json.loads((PLUGIN_ROOT / filename).read_bytes())["version"], __version__, filename)
        html = dashboard_html()
        self.assertIn(__version__, html)
        self.assertIn("roleRoutingBar", html)
        self.assertIn("priceInputPer1M", html)

    def test_antigravity_upgrade_preserves_local_state_and_binds_python(self) -> None:
        from scripts.install_files import install_files

        target = self.root / "安装 目录"
        install_files(target)
        manifest = target / "mcp_config.json"
        monitor = json.loads(manifest.read_bytes())["mcpServers"]["monitor"]
        self.assertEqual(monitor["command"], sys.executable)
        self.assertEqual(monitor["args"], ["${PLUGIN_ROOT}/mcp_server/server.py"])
        self.assertFalse((target / ".env").exists())
        self.assertFalse((target / "data").exists())
        self.assertFalse((target / "dist").exists())
        self.assertFalse((target / ".git").exists())
        local = {
            ".env": b"DEEPSEEK_API_KEY=keep-this\n",
            "data/usage_history.jsonl": b'{"local":true}\n',
            "config/settings.jsonc": b'// my policy\n{}',
            "config/providers.json": b'{"providers":{}}',
            "config/pricing.json": b'{"local":true}',
            "mcp_config.json": b'{"mcpServers":{"monitor":{"command":"my-custom-python"}}}',
        }
        for name, contents in local.items():
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
        (target / "config/roles.json").unlink()
        (target / "acp_server/server.py").write_bytes(b"# old")
        with contextlib.redirect_stdout(io.StringIO()):
            install_files(target)
            install_files(target, source=target)
        for name, contents in local.items():
            self.assertEqual((target / name).read_bytes(), contents)
        for name in ("config/roles.json", "acp_server/server.py"):
            self.assertEqual((target / name).read_bytes(), (PLUGIN_ROOT / name).read_bytes())

    def test_native_antigravity_installer_from_release_zip(self) -> None:
        import shutil
        import zipfile
        from scripts.package_plugin import build_plugin_bundle

        archive = self.root / "plugin.zip"
        build_plugin_bundle(output_path=archive)
        temporary = self.root / "extracted files"
        with zipfile.ZipFile(archive) as package:
            package.extractall(temporary)
        source = temporary / "zero-g-offload"
        target = self.root / "插件 [install]"
        env = {**os.environ, "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}
        if os.name == "nt":
            cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                   "-File", "install.ps1", "-TargetDir", str(target)]
        else:
            cmd = ["bash", "./install.sh", "--target-dir", str(target)]
        # Never let an installer add packages to a different Python in a test.
        binary = shutil.which("python" if os.name == "nt" else "python3", path=env["PATH"])
        if not binary or not Path(binary).samefile(sys.executable):
            self.skipTest("Installer would use another Python environment")
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                proc = subprocess.run(cmd, cwd=source, env=env, capture_output=True, timeout=45)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
                self.assertIn(b"Installation complete!", proc.stdout)
                self.assertEqual((target / "ui/dist/dashboard.html").read_bytes(),
                                 (source / "ui/dist/dashboard.html").read_bytes())
                monitor = json.loads((target / "mcp_config.json").read_bytes())["mcpServers"]["monitor"]
                self.assertTrue(Path(monitor["command"]).samefile(sys.executable))
                if attempt == 0:
                    self.assertEqual((target / ".env").read_bytes(), (source / ".env.example").read_bytes())
                    (target / ".env").write_bytes(b"DEEPSEEK_API_KEY=keep-local\n")
                    (target / "config/settings.jsonc").write_bytes(b'// keep\n{}')
                    (target / "data").mkdir(exist_ok=True)
                    (target / "data/usage_history.jsonl").write_bytes(b'{"keep":true}\n')
                else:
                    self.assertEqual((target / ".env").read_bytes(), b"DEEPSEEK_API_KEY=keep-local\n")
                    self.assertEqual((target / "config/settings.jsonc").read_bytes(), b'// keep\n{}')
                    self.assertEqual((target / "data/usage_history.jsonl").read_bytes(), b'{"keep":true}\n')

    def test_package_plugin_release_bundle_excludes_secrets(self) -> None:
        import zipfile
        from scripts.package_plugin import build_plugin_bundle

        out_zip = self.root / f"zero-g-offload-v{__version__}-plugin.zip"
        summary = build_plugin_bundle(output_path=out_zip)
        self.assertEqual(summary["version"], __version__)
        self.assertEqual(summary["status"], "ok")
        self.assertTrue(out_zip.is_file())
        self.assertGreater(summary["size_bytes"], 50_000)

        with zipfile.ZipFile(out_zip, "r") as zf:
            names = set(zf.namelist())
        self.assertIn("zero-g-offload/plugin.json", names)
        self.assertIn("zero-g-offload/CHANGELOG.md", names)
        for script in ("install.ps1", "install.sh", "scripts/install_files.py", "scripts/zero_g_offload.py",
                       "mcp_server/server.py", "acp_server/server.py"):
            self.assertIn("zero-g-offload/" + script, names)
        self.assertIn("zero-g-offload/scripts/install_codex.py", names)
        self.assertIn("zero-g-offload/skills/zero-g-offload/SKILL.md", names)
        self.assertIn("zero-g-offload/ui/dist/dashboard.html", names)
        self.assertNotIn("zero-g-offload/.env", names)
        self.assertFalse(any("/data/" in n or "/node_modules/" in n or "/tests/" in n for n in names))

    def test_mcp_v1_v2_dual_sdk_compat(self) -> None:
        import asyncio
        from mcp_server.server import mcp as mcp_srv

        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        ok_res = get_offload_status()
        # Both camelCase (mcp 1.x) and snake_case (mcp 2.x) properties must work identically
        self.assertIs(ok_res.isError, False)
        self.assertIs(ok_res.is_error, False)
        self.assertEqual(ok_res.structuredContent, ok_res.structured_content)
        self.assertTrue(ok_res.structured_content["ready"])

        err_res = get_usage_summary(period="bad_period")
        self.assertIs(err_res.isError, True)
        self.assertIs(err_res.is_error, True)

        async def _check_mcp_runtime() -> None:
            tools = await mcp_srv.list_tools()
            tool_names = {t.name for t in tools}
            self.assertIn("open_dashboard", tool_names)
            self.assertIn("get_offload_status", tool_names)
            resources = await mcp_srv.list_resources()
            self.assertTrue(any(str(r.uri) == APP_URI for r in resources))
            res_contents = await mcp_srv.read_resource(APP_URI)
            self.assertTrue(len(res_contents) >= 1)
            await mcp_srv.call_tool("get_offload_status", {})

        asyncio.run(_check_mcp_runtime())

    def test_v341_bugfix_regressions(self) -> None:
        # 1) Reasoning model (deepseek-reasoner) tool loop MUST echo reasoning_content intra-turn,
        #    and omit reasoning_content when saving cross-turn session history.
        step_bodies: list[dict] = []
        ws = self.root / "reasoner_ws"
        ws.mkdir()
        (ws / "note.txt").write_text("hello-reasoner", encoding="utf-8")

        class _ReasonerHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                ln = int(self.headers.get("Content-Length", "0"))
                req_json = json.loads(self.rfile.read(ln).decode("utf-8"))
                step_bodies.append(req_json)
                if len(step_bodies) == 1:
                    resp = {
                        "id": "r-1",
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "reasoning_content": "先读取 note.txt 确认内容",
                                    "tool_calls": [
                                        {
                                            "id": "call_r1",
                                            "type": "function",
                                            "function": {"name": "read_file", "arguments": json.dumps({"path": "note.txt"})},
                                        }
                                    ],
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
                    }
                else:
                    # Enforce DeepSeek API contract: assistant tool_calls msg MUST include reasoning_content
                    asst_msgs = [m for m in req_json["messages"] if m.get("role") == "assistant" and m.get("tool_calls")]
                    if not asst_msgs or "reasoning_content" not in asst_msgs[0]:
                        err = b'{"error":{"message":"Missing reasoning_content field in the assistant message"}}'
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err)))
                        self.end_headers()
                        self.wfile.write(err)
                        return
                    resp = {
                        "id": "r-2",
                        "choices": [{"message": {"role": "assistant", "content": "读取成功：hello-reasoner", "reasoning_content": "已完成"}}],
                        "usage": {"prompt_tokens": 80, "completion_tokens": 15, "total_tokens": 95},
                    }
                raw = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):  # noqa: A002
                return

        srv = http.server.HTTPServer(("127.0.0.1", 0), _ReasonerHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            upsert_provider(
                "ds-reasoner",
                {
                    "label": "DS Reasoner",
                    "adapter": "openai_compat",
                    "model": "deepseek-reasoner",
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "api_key_env": "",
                },
            )
            rc_r, res_r = self.run_cli(
                [
                    "run",
                    "--provider",
                    "ds-reasoner",
                    "--workdir",
                    str(ws),
                    "--task-name",
                    "reason-t1",
                    "--role",
                    "researcher",
                    "--task",
                    "检查 note.txt",
                ]
            )
            self.assertEqual(rc_r, 0)
            self.assertIn("hello-reasoner", res_r["final_message"])
            # Readonly logs must be written inside DSH_READONLY_LOGS_DIR
            ro_dir = Path(os.environ["DSH_READONLY_LOGS_DIR"]).resolve()
            self.assertEqual(Path(res_r["log_file"]).resolve().parent, ro_dir)
            sess_files = list((ro_dir / "sessions").glob("*.json"))
            self.assertEqual(len(sess_files), 1)
            saved_msgs = json.loads(sess_files[0].read_text(encoding="utf-8"))["messages"]
            self.assertTrue(all("reasoning_content" not in m for m in saved_msgs))
        finally:
            srv.shutdown()
            srv.server_close()

        # 2) ACP session/new role & mode must persist into session/prompt without re-passing role/mode,
        #    and ACP stdio subprocess must survive cp1252 pipe encoding with Chinese/symbol payloads.
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        disp = AcpDispatcher()
        s_new = disp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "session/new",
                "params": {"cwd": str(ws), "role": "researcher", "mode": "read-only"},
            }
        )
        sid = s_new["result"]["sessionId"]
        s_prompt = disp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "session/prompt",
                "params": {"sessionId": sid, "prompt": "保持只读会话角色"},
            }
        )
        self.assertEqual(s_prompt["result"]["stopReason"], "end_turn")
        s_loaded = disp.handle_request({"jsonrpc": "2.0", "id": 12, "method": "session/load", "params": {"sessionId": sid}})
        self.assertEqual(s_loaded["result"]["role"], "researcher")
        self.assertEqual(s_loaded["result"]["mode"], "read-only")

        cp_env = dict(os.environ)
        cp_env.pop("PYTHONUTF8", None)
        cp_env["PYTHONIOENCODING"] = "cp1252"
        acp_lines = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "zero_g/preflight", "params": {"prompt": "中文 • ★ ¥ 编码校验"}}),
            ]
        ).encode("utf-8") + b"\n"
        acp_proc = subprocess.run(
            [sys.executable, str(PLUGIN_ROOT / "acp_server" / "server.py")],
            input=acp_lines,
            capture_output=True,
            env=cp_env,
            timeout=15,
        )
        self.assertEqual(acp_proc.returncode, 0, acp_proc.stderr.decode("utf-8", "replace"))
        out_objs = [json.loads(ln) for ln in acp_proc.stdout.decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(out_objs), 2)
        self.assertTrue(out_objs[1]["result"]["dry_run"])

        # 3) grep_search must refuse files that resolve outside workdir (e.g. symlink escape)
        outside_secret = self.root / "outside_secret.txt"
        outside_secret.write_text("TOP_SECRET_MARKER_999", encoding="utf-8")
        inside_link = ws / "escaped_link.txt"
        symlink_created = False
        try:
            os.symlink(outside_secret, inside_link)
            symlink_created = True
        except OSError:
            pass
        ctx = SandboxContext(ws, mode="read-only")
        if symlink_created:
            grep_out = execute_sandbox_tool(ctx, "grep_search", {"pattern": "TOP_SECRET_MARKER_999"})
            self.assertNotIn("TOP_SECRET_MARKER_999", grep_out)
        # Also verify direct .env inside workdir is skipped by grep_search
        (ws / ".env").write_text("TOP_SECRET_MARKER_999=1\n", encoding="utf-8")
        grep_env_out = execute_sandbox_tool(ctx, "grep_search", {"pattern": "TOP_SECRET_MARKER_999"})
        self.assertNotIn("TOP_SECRET_MARKER_999", grep_env_out)


if __name__ == "__main__":
    unittest.main()
