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
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from acp_server.server import AcpDispatcher  # noqa: E402
from zero_g_offload import __version__  # noqa: E402
from zero_g_offload.adapters.base import ExecutionRequest  # noqa: E402
from zero_g_offload.adapters.cli_adapters import ClaudeCodeAdapter, CodexCliAdapter  # noqa: E402
from zero_g_offload.cli import main as cli_main  # noqa: E402
from zero_g_offload.prompts import build_prompt  # noqa: E402
from zero_g_offload.state import TaskStateStore  # noqa: E402
from zero_g_offload.config import (  # noqa: E402
    apply_policy_preset,
    load_env_vars,
    load_policy,
    load_settings,
    parse_dotenv,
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
)
from zero_g_offload.providers import (  # noqa: E402
    delete_provider,
    is_local_free_provider,
    load_providers,
    mask_secret,
    set_active_provider,
    set_env_secret,
    upsert_provider,
)
from zero_g_offload.telemetry import (  # noqa: E402
    append_usage_record,
    detect_conversation_meta,
    load_usage_records,
    summarize_usage,
)
from mcp_server.server import (  # noqa: E402
    APP_URI,
    app_apply_preset,
    app_delete_provider,
    app_get_dashboard_state,
    app_set_active_provider,
    app_set_display_currency,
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


if __name__ == "__main__":
    unittest.main()
