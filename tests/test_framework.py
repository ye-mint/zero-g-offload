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
from zero_g_offload.cli import main as cli_main  # noqa: E402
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
)
from zero_g_offload.providers import (  # noqa: E402
    delete_provider,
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
                    "allow_auto_delegate": True,
                    "intensity": "balanced",
                    "context_load_threshold_pct": 60,
                    "min_lines_threshold": 80,
                    "min_files_threshold": 2,
                    "min_steps_threshold": 4,
                    "max_turns_per_task": 8,
                    "daily_token_limit": 2000000,
                    "daily_call_limit": 30,
                    "daily_cost_limit_cny": 20.0,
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
                "model": "deepseek-flash",
                "usage": {"input_tokens": 100000, "output_tokens": 50000, "total_tokens": 150000},
            }
        )
        append_usage_record(
            {
                "timestamp": "2026-11-25T10:00:00+08:00",
                "conversation_id": "conv-other",
                "conversation_label": "对话02",
                "model": "deepseek-chat",
                "usage": {"input_tokens": 200000, "output_tokens": 100000, "total_tokens": 300000},
            }
        )
        summary = summarize_usage(load_usage_records(), today="2026-12-01")
        self.assertEqual(summary["today"]["calls"], 1)
        self.assertEqual(summary["this_week"]["calls"], 1)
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
        append_usage_record(
            {
                "model": "deepseek-chat",
                "usage": {"input_tokens": 1_000_000, "output_tokens": 2_000_000, "total_tokens": 3_000_000},
            }
        )
        # Cost > 5 CNY; conservative limit = 5 CNY (daily_limit_mode=cost)
        apply_policy_preset("conservative")
        self.assertEqual(load_policy()["daily_cost_limit_cny"], 5.0)
        self.assertEqual(load_policy()["daily_limit_mode"], "cost")
        self.assertEqual(load_policy()["context_load_threshold_pct"], 75)
        rc, res = self.run_cli(["run", "--workdir", str(self.workdir), "--task", "应被费用熔断"])
        self.assertEqual(rc, 2)
        self.assertEqual(res["error_code"], "POLICY_DAILY_LIMIT_EXCEEDED")

        # Switching preset preserves daily_limit_mode ("cost" stays "cost"; "tokens" stays "tokens")
        apply_policy_preset("balanced")
        self.assertEqual(load_policy()["context_load_threshold_pct"], 60)
        apply_policy_preset("aggressive")
        self.assertEqual(load_policy()["context_load_threshold_pct"], 40)
        self.assertEqual(load_policy()["daily_limit_mode"], "cost")
        self.assertEqual(load_policy()["daily_cost_limit_cny"], 50.0)
        rc_ok, _res_ok = self.run_cli(["run", "--workdir", str(self.workdir), "--task", "按金额未超50元不应被3M token阻断"])
        self.assertEqual(rc_ok, 0)

        # In tokens mode, high token cap permits while cost cap is ignored; low token cap blocks
        save_policy({**load_policy(), "daily_limit_mode": "tokens", "daily_token_limit": 2_500_000, "daily_cost_limit_cny": 1.0})
        apply_policy_preset("balanced")
        self.assertEqual(load_policy()["daily_limit_mode"], "tokens")
        rc_tok, res_tok = self.run_cli(["run", "--workdir", str(self.workdir), "--task", "应被Token上限熔断"])
        self.assertEqual(rc_tok, 2)
        self.assertEqual(res_tok["error_code"], "POLICY_DAILY_LIMIT_EXCEEDED")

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
        self.assertEqual(res_open.structuredContent["settings"]["ui"]["language"], "zh-CN")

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

    def test_acp_server_initialize_and_status(self) -> None:
        self.env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
        dispatcher = AcpDispatcher()
        init_resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertIsNotNone(init_resp)
        assert init_resp is not None
        self.assertEqual(init_resp["result"]["agentInfo"]["name"], "zero-g-offload")
        self.assertIn("session/prompt", init_resp["result"]["supportedMethods"])

        status_resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 2, "method": "zero_g/status", "params": {}})
        self.assertIsNotNone(status_resp)
        assert status_resp is not None
        self.assertTrue(status_resp["result"]["ready"])

        pol_resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 3, "method": "zero_g/policy", "params": {}})
        self.assertIsNotNone(pol_resp)
        assert pol_resp is not None
        self.assertIn("context_load_threshold_pct", pol_resp["result"])


if __name__ == "__main__":
    unittest.main()
