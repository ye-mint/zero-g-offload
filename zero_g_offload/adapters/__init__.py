"""Standardized subagent adapter interfaces and registry."""

from .base import (
    ExecutionRequest,
    ExecutionResult,
    SubagentAdapter,
    TokenUsage,
    build_primary_agent_tip,
    get_recovery_scope,
)
from .registry import get_adapter, list_adapter_types

__all__ = [
    "ExecutionRequest",
    "ExecutionResult",
    "SubagentAdapter",
    "TokenUsage",
    "build_primary_agent_tip",
    "get_adapter",
    "get_recovery_scope",
    "list_adapter_types",
]
