"""API & Agent provider management, masked secret handling, and MCP host export."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from .adapters import get_adapter, list_adapter_types
from .config import DEFAULT_CONFIG_DIR, FRAMEWORK_ROOT, load_roles, resolve_env_file
from .io_utils import atomic_write_text, file_lock

ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")

# Verified official environment variable names and default endpoints per vendor.
VENDOR_PRESETS: list[dict[str, str]] = [
    {
        "vendor": "deepseek-harness",
        "label": "DeepSeek Harness (本地 Agent)",
        "adapter": "dsh",
        "default_model": "deepseek-flash",
        "api_key_env": "DEEPSEEK_API_KEY",
        "base_url": "",
        "command": "",
    },
    {
        "vendor": "deepseek",
        "label": "DeepSeek 官方 API",
        "adapter": "openai_compat",
        "default_model": "deepseek-chat",
        "api_key_env": "DEEPSEEK_API_KEY",
        "base_url": "https://api.deepseek.com/v1",
        "command": "",
    },
    {
        "vendor": "openai",
        "label": "OpenAI 官方 API",
        "adapter": "openai_compat",
        "default_model": "gpt-4o-mini",
        "api_key_env": "OPENAI_API_KEY",
        "base_url": "https://api.openai.com/v1",
        "command": "",
    },
    {
        "vendor": "anthropic-claude-code",
        "label": "Anthropic Claude Code (CLI)",
        "adapter": "claude_code",
        "default_model": "claude-sonnet-4",
        "api_key_env": "ANTHROPIC_API_KEY",
        "base_url": "",
        "command": "claude",
    },
    {
        "vendor": "openai-codex",
        "label": "OpenAI Codex (CLI)",
        "adapter": "codex_cli",
        "default_model": "o4-mini",
        "api_key_env": "OPENAI_API_KEY",
        "base_url": "",
        "command": "codex",
    },
    {
        "vendor": "google-gemini",
        "label": "Google Gemini (OpenAI 兼容)",
        "adapter": "openai_compat",
        "default_model": "gemini-2.5-flash",
        "api_key_env": "GEMINI_API_KEY",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "command": "",
    },
    {
        "vendor": "openrouter",
        "label": "OpenRouter",
        "adapter": "openai_compat",
        "default_model": "deepseek/deepseek-chat",
        "api_key_env": "OPENROUTER_API_KEY",
        "base_url": "https://openrouter.ai/api/v1",
        "command": "",
    },
    {
        "vendor": "siliconflow",
        "label": "硅基流动 SiliconFlow",
        "adapter": "openai_compat",
        "default_model": "deepseek-ai/DeepSeek-V3",
        "api_key_env": "SILICONFLOW_API_KEY",
        "base_url": "https://api.siliconflow.cn/v1",
        "command": "",
    },
    {
        "vendor": "dashscope",
        "label": "阿里云百炼 DashScope",
        "adapter": "openai_compat",
        "default_model": "qwen-plus",
        "api_key_env": "DASHSCOPE_API_KEY",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "command": "",
    },
    {
        "vendor": "moonshot",
        "label": "月之暗面 Moonshot (Kimi)",
        "adapter": "openai_compat",
        "default_model": "kimi-k2-0711-preview",
        "api_key_env": "MOONSHOT_API_KEY",
        "base_url": "https://api.moonshot.cn/v1",
        "command": "",
    },
    {
        "vendor": "zhipu",
        "label": "智谱 AI BigModel (GLM)",
        "adapter": "openai_compat",
        "default_model": "glm-4-plus",
        "api_key_env": "ZHIPUAI_API_KEY",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "command": "",
    },
    {
        "vendor": "volcengine",
        "label": "火山引擎方舟 Ark (豆包)",
        "adapter": "openai_compat",
        "default_model": "doubao-1-5-pro-32k",
        "api_key_env": "ARK_API_KEY",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "command": "",
    },
    {
        "vendor": "xai",
        "label": "xAI (Grok)",
        "adapter": "openai_compat",
        "default_model": "grok-3-mini",
        "api_key_env": "XAI_API_KEY",
        "base_url": "https://api.x.ai/v1",
        "command": "",
    },
    {
        "vendor": "groq",
        "label": "Groq",
        "adapter": "openai_compat",
        "default_model": "llama-3.3-70b-versatile",
        "api_key_env": "GROQ_API_KEY",
        "base_url": "https://api.groq.com/openai/v1",
        "command": "",
    },
    {
        "vendor": "ollama",
        "label": "Ollama (本地模型，无需密钥)",
        "adapter": "openai_compat",
        "default_model": "qwen2.5-coder:14b",
        "api_key_env": "",
        "base_url": "http://127.0.0.1:11434/v1",
        "command": "",
    },
]

_VENDOR_MAP: dict[str, dict[str, str]] = {item["vendor"]: item for item in VENDOR_PRESETS}


def is_local_free_provider(provider_cfg: dict[str, Any], provider_id: str = "") -> bool:
    """Return True for zero-cost local inference providers (e.g. Ollama), excluding paid local proxies."""
    if bool(provider_cfg.get("local_free")):
        return True
    vendor = str(provider_cfg.get("vendor") or "").strip().lower()
    pid = provider_id.strip().lower()
    base_url = str(provider_cfg.get("base_url") or "").strip().lower()
    if vendor == "ollama" or pid == "ollama" or pid.startswith("ollama-"):
        return True
    return ":11434" in base_url


def list_vendor_presets() -> list[dict[str, str]]:
    """Return hardcoded third-party vendor presets with verified env var bindings."""
    return [dict(item) for item in VENDOR_PRESETS]


def default_custom_key_env(provider_id: str) -> str:
    """Derive a deterministic env var name for custom providers."""
    normalized = re.sub(r"[^A-Z0-9]+", "_", provider_id.strip().upper()).strip("_")
    return f"CUSTOM_{normalized}_API_KEY" if normalized else "CUSTOM_API_KEY"


def resolve_providers_file(
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> Path:
    """Resolve providers.json path from explicit arg, DSH_PROVIDERS_FILE, or config dir."""
    if providers_file is not None:
        return Path(providers_file).expanduser().resolve()
    override = os.environ.get("DSH_PROVIDERS_FILE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (config_dir or DEFAULT_CONFIG_DIR) / "providers.json"


def _default_providers_payload() -> dict[str, Any]:
    return {
        "active_provider": "deepseek-harness",
        "fallback_provider": "",
        "role_providers": {},
        "providers": {
            "deepseek-harness": {
                "label": "DeepSeek Harness (本地 Agent)",
                "adapter": "dsh",
                "model": "deepseek-flash",
                "api_key_env": "DEEPSEEK_API_KEY",
                "base_url": "",
                "command": "",
                "args_template": [],
                "description": "DeepSeek Harness 本地无头子代理（支持完整读写与终端自测）",
            }
        },
    }


def load_providers(
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> dict[str, Any]:
    """Load providers configuration from disk."""
    target = resolve_providers_file(config_dir=config_dir, providers_file=providers_file)
    if not target.is_file():
        return _default_providers_payload()
    loaded = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict) or not isinstance(loaded.get("providers"), dict):
        return _default_providers_payload()
    return loaded


def save_providers(
    payload: dict[str, Any],
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> dict[str, Any]:
    """Persist providers configuration to disk."""
    target = resolve_providers_file(config_dir=config_dir, providers_file=providers_file)
    atomic_write_text(
        target,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )
    return payload


def get_provider(
    provider_id: str | None = None,
    *,
    role: str | None = None,
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Return (provider_id, provider_cfg) for explicit id, role binding, or active_provider."""
    data = load_providers(config_dir=config_dir, providers_file=providers_file)
    providers = data.get("providers", {})
    explicit = (provider_id or "").strip()
    if explicit:
        pid = explicit
    elif role and isinstance(data.get("role_providers"), dict):
        role_pid = str(data["role_providers"].get(role) or "").strip()
        pid = role_pid if (role_pid and role_pid in providers) else str(data.get("active_provider") or "").strip()
    else:
        pid = str(data.get("active_provider") or "").strip()
    if pid not in providers:
        raise ValueError(f"未找到供应商 '{pid}'，可用: {', '.join(providers.keys())}")
    return pid, dict(providers[pid])


def set_active_provider(
    provider_id: str,
    *,
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> dict[str, Any]:
    """Switch active_provider in providers.json."""
    data = load_providers(config_dir=config_dir, providers_file=providers_file)
    if provider_id not in data.get("providers", {}):
        raise ValueError(f"未找到供应商 '{provider_id}'")
    data["active_provider"] = provider_id
    return save_providers(data, config_dir=config_dir, providers_file=providers_file)


def set_fallback_provider(
    provider_id: str | None,
    *,
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> dict[str, Any]:
    """Set or clear fallback_provider in providers.json."""
    data = load_providers(config_dir=config_dir, providers_file=providers_file)
    clean = (provider_id or "").strip()
    if clean and clean not in data.get("providers", {}):
        raise ValueError(f"未找到备选供应商 '{clean}'")
    data["fallback_provider"] = clean
    return save_providers(data, config_dir=config_dir, providers_file=providers_file)


def get_fallback_provider(
    *,
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Return (provider_id, provider_cfg) for configured fallback_provider, or None."""
    data = load_providers(config_dir=config_dir, providers_file=providers_file)
    pid = str(data.get("fallback_provider") or "").strip()
    providers = data.get("providers", {})
    if not pid or pid not in providers:
        return None
    return pid, dict(providers[pid])


def set_role_provider(
    role: str,
    provider_id: str | None,
    *,
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> dict[str, Any]:
    """Bind or clear a role-specific provider override in providers.json."""
    clean_role = (role or "").strip()
    valid_roles = load_roles(config_dir=config_dir)
    if clean_role not in valid_roles:
        raise ValueError(f"未知角色 '{clean_role}'，可用角色: {', '.join(valid_roles.keys())}")
    data = load_providers(config_dir=config_dir, providers_file=providers_file)
    clean_pid = (provider_id or "").strip()
    if clean_pid.lower() in ("none", "default", "active"):
        clean_pid = ""
    if clean_pid and clean_pid not in data.get("providers", {}):
        raise ValueError(f"未找到供应商 '{clean_pid}'")
    role_map = data.get("role_providers")
    if not isinstance(role_map, dict):
        role_map = {}
    if clean_pid:
        role_map[clean_role] = clean_pid
    else:
        role_map.pop(clean_role, None)
    data["role_providers"] = role_map
    return save_providers(data, config_dir=config_dir, providers_file=providers_file)


def upsert_provider(
    provider_id: str,
    cfg: dict[str, Any],
    *,
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> dict[str, Any]:
    """Create or update a provider entry with validated adapter type."""
    pid = provider_id.strip().lower()
    if not PROVIDER_ID_RE.match(pid):
        raise ValueError("供应商 ID 仅允许小写字母、数字、'-' 和 '_'（1-48 字符）")

    source = str(cfg.get("source") or "custom").strip()
    if source not in ("preset", "custom"):
        source = "custom"
    vendor = str(cfg.get("vendor") or "").strip()

    preset = _VENDOR_MAP.get(vendor) if source == "preset" else None
    adapter_type = str(
        cfg.get("adapter") or (preset["adapter"] if preset else "openai_compat")
    ).strip()
    valid_types = {item["type"] for item in list_adapter_types()}
    if adapter_type not in valid_types:
        raise ValueError(f"不支持的适配器类型 '{adapter_type}'")

    raw_args = cfg.get("args_template") or []
    if isinstance(raw_args, str):
        args_list = [part for part in raw_args.split() if part]
    elif isinstance(raw_args, list):
        args_list = [str(item) for item in raw_args]
    else:
        raise ValueError("args_template 必须是字符串数组")

    if preset is not None:
        api_key_env = preset["api_key_env"]
        base_url = str(cfg.get("base_url") or preset["base_url"]).strip()
        command = str(cfg.get("command") or preset["command"]).strip()
        default_model = preset["default_model"]
    else:
        if "api_key_env" in cfg:
            api_key_env = str(cfg.get("api_key_env") or "").strip().upper()
        else:
            api_key_env = default_custom_key_env(pid)
        base_url = str(cfg.get("base_url") or "").strip()
        command = str(cfg.get("command") or "").strip()
        default_model = "deepseek-chat"

    clean_entry = {
        "label": str(cfg.get("label") or (preset["label"] if preset else pid)).strip(),
        "adapter": adapter_type,
        "model": str(cfg.get("model") or default_model).strip(),
        "api_key_env": api_key_env,
        "base_url": base_url,
        "command": command,
        "args_template": args_list,
        "source": source,
        "vendor": vendor,
        "description": str(cfg.get("description") or "").strip(),
    }
    if clean_entry["api_key_env"] and not ENV_KEY_RE.match(clean_entry["api_key_env"]):
        raise ValueError("api_key_env 必须是合法的大写环境变量名（如 OPENAI_API_KEY）")

    data = load_providers(config_dir=config_dir, providers_file=providers_file)
    data.setdefault("providers", {})[pid] = clean_entry
    if not data.get("active_provider"):
        data["active_provider"] = pid
    return save_providers(data, config_dir=config_dir, providers_file=providers_file)


def delete_provider(
    provider_id: str,
    *,
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> dict[str, Any]:
    """Delete a non-active provider entry."""
    data = load_providers(config_dir=config_dir, providers_file=providers_file)
    providers = data.get("providers", {})
    if provider_id not in providers:
        raise ValueError(f"未找到供应商 '{provider_id}'")
    if data.get("active_provider") == provider_id:
        raise ValueError("不能删除当前正在激活的供应商，请先切换到其他供应商")
    if len(providers) <= 1:
        raise ValueError("至少需要保留一个供应商配置")
    del providers[provider_id]
    if str(data.get("fallback_provider") or "").strip() == provider_id:
        data["fallback_provider"] = ""
    role_map = data.get("role_providers")
    if isinstance(role_map, dict):
        for rkey in [k for k, v in role_map.items() if str(v or "").strip() == provider_id]:
            del role_map[rkey]
    return save_providers(data, config_dir=config_dir, providers_file=providers_file)


def mask_secret(value: str) -> str:
    """Return a masked preview of an API key, never exposing the full secret."""
    clean = value.strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "*" * len(clean)
    return f"{clean[:4]}...{clean[-4:]}"


def set_env_secret(
    key: str,
    value: str,
    *,
    env_file: Path | str | None = None,
) -> Path:
    """Safely update or append KEY=VALUE in .env while preserving comments and other keys."""
    clean_key = key.strip()
    if not ENV_KEY_RE.match(clean_key):
        raise ValueError(f"非法环境变量名: {clean_key}")
    clean_val = value.strip().replace("\r", "").replace("\n", "")
    target = resolve_env_file(env_file)
    with file_lock(target):
        lines: list[str] = []
        if target.is_file():
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()

        updated = False
        new_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k = stripped.split("=", 1)[0].strip()
                if k == clean_key:
                    new_lines.append(f"{clean_key}={clean_val}")
                    updated = True
                    continue
            new_lines.append(line)

        if not updated:
            new_lines.append(f"{clean_key}={clean_val}")

        atomic_write_text(target, "\n".join(new_lines) + "\n")
    return target


def list_providers_with_status(
    env: dict[str, str],
    *,
    config_dir: Path | None = None,
    providers_file: Path | str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Return (active_provider_id, enriched_provider_list) with masked keys & health."""
    data = load_providers(config_dir=config_dir, providers_file=providers_file)
    active = str(data.get("active_provider") or "")
    items: list[dict[str, Any]] = []

    for pid, cfg in data.get("providers", {}).items():
        adapter_type = str(cfg.get("adapter") or "dsh")
        try:
            health = get_adapter(adapter_type).check_health(cfg, env)
        except Exception as exc:  # noqa: BLE001
            health = {"ready": False, "error": str(exc)}

        key_env = str(cfg.get("api_key_env") or "").strip()
        secret_val = env.get(key_env, "").strip() if key_env else ""
        items.append(
            {
                "id": pid,
                "active": pid == active,
                **cfg,
                "api_key_configured": bool(secret_val) if key_env else True,
                "api_key_masked": mask_secret(secret_val) if secret_val else "",
                "health": health,
            }
        )
    return active, items


def codex_server_config() -> dict[str, Any]:
    """Use this Python environment and the existing installation for both Codex entrypoints."""
    return {
        "command": Path(sys.executable).as_posix(),
        "args": ["-B", "-X", "utf8", (FRAMEWORK_ROOT / "mcp_server/server.py").as_posix()],
    }


def antigravity_server_config() -> dict[str, Any]:
    """Bind monitor to the Python environment chosen by the installer."""
    return {"command": sys.executable, "args": ["${PLUGIN_ROOT}/mcp_server/server.py"]}


def build_mcp_client_configs() -> dict[str, Any]:
    """Generate ready-to-copy MCP and ACP client snippets for external host agents."""
    server_script = str((FRAMEWORK_ROOT / "mcp_server" / "server.py").resolve())
    acp_script = str((FRAMEWORK_ROOT / "acp_server" / "server.py").resolve())
    delegate_script = str((FRAMEWORK_ROOT / "scripts" / "zero_g_offload.py").resolve())
    python_exe = sys.executable
    codex = codex_server_config()

    standard_mcp_entry = {"command": python_exe, "args": [server_script]}
    mcp_config = {"mcpServers": {"zero-g-offload": standard_mcp_entry}}
    agent = {"command": python_exe, "args": [acp_script]}
    acp_config = {"agent_servers": {"zero-g-offload": agent}}

    return {
        "server_script": server_script,
        "acp_script": acp_script,
        "delegate_script": delegate_script,
        "hosts": {
            "antigravity": {
                "title": "Antigravity",
                "note": "启用插件后由 mcp_config.json 注册 zero-g-offload_monitor。升级后重启 monitor。",
                "config": {"mcpServers": {"monitor": antigravity_server_config()}},
            },
            "mcp": {
                "title": "MCP (stdio)",
                "note": "合并 mcpServers 中的服务，或在客户端填写 command 和 args。MCP 查询状态和用量，派单使用 ACP 或 CLI。",
                "config": mcp_config,
            },
            "claude-code": {
                "title": "Claude Code (.mcp.json)",
                "note": "将 mcpServers 中的服务合并到项目的 .mcp.json，可查询状态、用量和费用。",
                "config": mcp_config,
            },
            "codex": {
                "title": "OpenAI Codex",
                "note": "在安装目录运行 python scripts/install_codex.py 安装插件和技能。仅需 MCP 时，可将下方 TOML 写入 ~/.codex/config.toml。两种方式任选一种。",
                "toml": (
                    '[mcp_servers.zero_g_offload]\n'
                    f'command = {json.dumps(codex["command"], ensure_ascii=False)}\n'
                    f'args = {json.dumps(codex["args"], ensure_ascii=False)}\n'
                ),
            },
            "acp": {
                "title": "Agent Client Protocol (ACP · JSON-RPC 2.0 stdio)",
                "note": "将 command 和 args 注册为本地 ACP 代理。Zed 可用 --host zed，JetBrains 可用 --host jetbrains。",
                "config": acp_config,
            },
            "zed": {
                "title": "Zed (ACP)",
                "note": "将 agent_servers 中的自定义代理合并到 Zed 的 settings.json。",
                "config": {
                    "agent_servers": {
                        "zero-g-offload": {"type": "custom", **agent},
                    }
                },
            },
            "jetbrains": {
                "title": "JetBrains (ACP)",
                "note": "将 agent_servers 中的代理合并到 ~/.jetbrains/acp.json。",
                "config": acp_config,
            },
            "harness-workbuddy": {
                "title": "DeepSeek Harness / WorkBuddy",
                "note": "使用下方 MCP 配置，或在安装目录运行 CLI 检查命令。",
                "config": mcp_config,
                "cli_example": "python scripts/zero_g_offload.py doctor",
            },
        },
    }
