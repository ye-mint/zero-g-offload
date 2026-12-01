"""Standardized subagent adapter interfaces and registry."""

from .base import ExecutionRequest, ExecutionResult, SubagentAdapter, TokenUsage
from .registry import get_adapter, list_adapter_types

__all__ = [
    "ExecutionRequest",
    "ExecutionResult",
    "SubagentAdapter",
    "TokenUsage",
    "get_adapter",
    "list_adapter_types",
]
