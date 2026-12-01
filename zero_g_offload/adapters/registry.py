"""Registry mapping adapter_type strings to SubagentAdapter instances."""

from __future__ import annotations

from .base import SubagentAdapter
from .cli_adapters import ClaudeCodeAdapter, CodexCliAdapter, GenericCliAdapter
from .dsh_adapter import DshAdapter
from .openai_compat_adapter import OpenAICompatAdapter

_ADAPTERS: dict[str, SubagentAdapter] = {
    "dsh": DshAdapter(),
    "openai_compat": OpenAICompatAdapter(),
    "claude_code": ClaudeCodeAdapter(),
    "codex_cli": CodexCliAdapter(),
    "generic_cli": GenericCliAdapter(),
}


def get_adapter(adapter_type: str) -> SubagentAdapter:
    """Return the SubagentAdapter instance for adapter_type."""
    adapter = _ADAPTERS.get(adapter_type)
    if adapter is None:
        raise ValueError(
            f"未知适配器类型 '{adapter_type}'，可选: {', '.join(_ADAPTERS.keys())}"
        )
    return adapter


def list_adapter_types() -> list[dict[str, str]]:
    """Return metadata for all registered adapters."""
    return [
        {"type": key, "display_name": adapter.display_name}
        for key, adapter in _ADAPTERS.items()
    ]
