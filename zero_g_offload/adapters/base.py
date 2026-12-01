"""Abstract contracts for universal subagent execution across providers and CLI agents."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class TokenUsage:
    """Normalized token accounting shared by every adapter."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    total_tokens: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass
class ExecutionRequest:
    """Standard request passed to any SubagentAdapter implementation."""

    workdir: Path
    prompt: str
    mode: str = "workspace-write"
    add_dirs: list[str] = field(default_factory=list)
    patch_paths: list[str] = field(default_factory=list)
    session_id: str | None = None
    log_dir: Path | None = None
    timeout: int = 300
    max_chars: int = 2500
    env_file_path: Path | None = None
    task_name: str | None = None
    role: str | None = None
    model_override: str | None = None


@dataclass
class ExecutionResult:
    """Normalized response returned by every SubagentAdapter."""

    status: str
    exit_code: int
    session_id: str | None = None
    duration_sec: float = 0.0
    steps: int = 0
    usage: TokenUsage = field(default_factory=TokenUsage)
    final_message: str = ""
    log_file: str = ""
    error_code: str | None = None
    error_message: str | None = None
    stderr_tail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "exit_code": self.exit_code,
            "session_id": self.session_id,
            "duration_sec": self.duration_sec,
            "steps": self.steps,
            "usage": self.usage.to_dict(),
            "final_message": self.final_message,
            "log_file": self.log_file,
        }
        if self.error_code:
            payload["error_code"] = self.error_code
        if self.error_message:
            payload["error_message"] = self.error_message
        if self.stderr_tail:
            payload["stderr_tail"] = self.stderr_tail
        return payload


class SubagentAdapter(ABC):
    """Standard interface implemented by dsh, OpenAI-compatible HTTP, and external CLI agents."""

    adapter_type: str = "base"
    display_name: str = "Base Adapter"

    @abstractmethod
    def execute(
        self,
        request: ExecutionRequest,
        provider_cfg: dict[str, Any],
        env: dict[str, str],
    ) -> ExecutionResult:
        """Execute a subagent task and return normalized ExecutionResult."""

    @abstractmethod
    def check_health(
        self,
        provider_cfg: dict[str, Any],
        env: dict[str, str],
    ) -> dict[str, Any]:
        """Inspect binary/URL/credential readiness without mutating external state."""
