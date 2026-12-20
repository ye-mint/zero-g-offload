"""Abstract contracts for universal subagent execution across providers and CLI agents."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


_LIMIT_TIPS: dict[str, str] = {
    "daily_token_limit": "已触发【每日有效 Token 上限】熔断",
    "daily_call_limit": "已触发【每日调用次数上限】熔断",
    "daily_cost_limit_cny": "已触发【每日费用上限 (CNY)】熔断",
    "max_turns_per_task": "已触发【单任务最大续接轮次上限】熔断",
    "max_call_duration_sec": "已触发【单次调用最长耗时超时】熔断",
    "idle_timeout_sec": "已触发【子代理无输出空闲超时】熔断",
    "enabled": "已触发【插件总开关关闭】限制",
    "allowed_modes": "已触发【沙箱权限模式限制】熔断",
}

TASK_SCOPED_ERRORS = {"SUBAGENT_IDLE_TIMEOUT", "SUBAGENT_TIMEOUT", "POLICY_MAX_TURNS_EXCEEDED"}
_TASK_SCOPED_LIMIT_TYPES = {"idle_timeout_sec", "max_call_duration_sec", "max_turns_per_task"}


def get_recovery_scope(error_code: str, limit_type: str | None = None) -> str:
    """Return 'task' for single-task timeouts/turn caps, or 'session' for global hard stops."""
    if error_code in TASK_SCOPED_ERRORS or (limit_type or "") in _TASK_SCOPED_LIMIT_TYPES:
        return "task"
    return "session"


def build_primary_agent_tip(
    error_code: str,
    detail: str = "",
    *,
    limit_type: str | None = None,
) -> str:
    """Build an explicit circuit-breaker tip instructing the primary agent on recovery."""
    reason_label = _LIMIT_TIPS.get(limit_type or "", "")
    if not reason_label:
        code_map = {
            "SUBAGENT_IDLE_TIMEOUT": "子代理长时间未生成内容（空闲超时）",
            "SUBAGENT_TIMEOUT": "子代理执行超过单次耗时上限",
            "SUBAGENT_CANCELLED": "子代理执行被中断取消",
            "SUBAGENT_UNREACHABLE": "子代理模型或服务端无法连接",
            "DSH_NOT_FOUND": "未找到 DeepSeek Harness (dsh) 可执行文件",
            "CLI_NOT_FOUND": "未找到外部子代理 CLI 命令",
            "MISSING_CREDENTIAL": "缺少有效的 API 密钥凭据",
            "INVALID_PROVIDER": "指定的子代理服务商无效或不存在",
        }
        reason_label = code_map.get(error_code, f"子代理调用异常 ({error_code})")

    detail_part = f" 详情: {detail}" if detail else ""
    if get_recovery_scope(error_code, limit_type) == "task":
        return (
            f"[ZERO-G 任务超时提示] {reason_label}。{detail_part}"
            " 请勿原样死循环重试本单任务：请先检查实时日志与已落盘文件，"
            "若已记录 session_id 可将任务拆小粒度（建议 3–5 个文件/单）后用 resume 续接，"
            "或由主代理仅接管当前超时子任务（不影响后续其他独立模块继续委派子代理）。"
        )
    return (
        f"[ZERO-G 熔断提示] {reason_label}。{detail_part}"
        " 请主代理立即停止重试或空转等待，改为由主代理亲自接管任务或直接向用户说明触发原因。"
    )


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
            "effective_tokens": self.input_tokens + self.output_tokens,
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
    timeout: int = 600
    idle_timeout: int = 180
    max_chars: int = 2500
    env_file_path: Path | None = None
    task_name: str | None = None
    role: str | None = None
    model_override: str | None = None
    on_session_id: Any = None
    on_progress: Any = None
    cancel_event: Any = None
    raw_task_text: str | None = None
    role_cfg: dict[str, Any] | None = None
    raw_prompt: bool = False
    max_output_tokens: int | None = None
    enable_tools: bool | None = None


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
    full_final_message: str = ""
    log_file: str = ""
    error_code: str | None = None
    error_message: str | None = None
    stderr_tail: str | None = None
    limit_type: str | None = None
    recovery_scope: str | None = None
    primary_agent_tip: str | None = None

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
        if self.limit_type:
            payload["limit_type"] = self.limit_type
        if self.recovery_scope:
            payload["recovery_scope"] = self.recovery_scope
        if self.primary_agent_tip:
            payload["primary_agent_tip"] = self.primary_agent_tip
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
