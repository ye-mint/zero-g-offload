"""Prompt assembly for subagent collaboration protocol and role instructions."""

from __future__ import annotations

from typing import Mapping

PROTOCOL_PREFIX = """[子代理协作协议]
你是上级主代理委派的执行子代理。请严格在当前工作目录内细化并落实以下任务：
1. 仅在授权工作目录内操作，不要修改无关目录，也不要擅自创建多余的顶层目录或临时文件夹。
2. 若当前权限允许修改文件，完成后务必自行运行相关测试或命令验证结果。
3. 为节省主代理上下文 Token，最终回复请保持精简结构化，仅包含：
   - 完成摘要
   - 改动文件
   - 自测结果
   - 遗留问题（如无则写“无”）"""


def build_system_prompt(
    role_cfg: Mapping[str, str] | None = None,
    *,
    mode: str = "workspace-write",
) -> str:
    """Build the stable system prompt for chat-completions adapters to maximize prefix caching."""
    sections = [PROTOCOL_PREFIX]
    if mode == "read-only":
        sections.append(
            "[权限边界]\n当前为只读模式（read-only）：严禁编辑、创建文件或运行写入命令，仅通过只读检索输出结构化分析结果。"
        )
    if role_cfg and role_cfg.get("instructions", "").strip():
        sections.append(f"[角色职责]\n{role_cfg['instructions'].strip()}")
    return "\n\n".join(sections)


def _trim_history_messages(
    history: list[dict[str, str]],
    *,
    max_messages: int = 20,
    max_chars: int = 120_000,
) -> list[dict[str, str]]:
    """Keep the most recent user/assistant turns within message-count and char budgets."""
    convo = [
        {"role": str(m["role"]), "content": str(m["content"])}
        for m in history
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()
    ]
    if len(convo) > max_messages:
        convo = convo[-max_messages:]
    total = sum(len(m["content"]) for m in convo)
    while len(convo) > 2 and total > max_chars:
        drop_count = 2 if len(convo) >= 2 and convo[0]["role"] == "user" and convo[1]["role"] == "assistant" else 1
        dropped = convo[:drop_count]
        convo = convo[drop_count:]
        total -= sum(len(m["content"]) for m in dropped)
    return convo


def build_chat_messages(
    task_text: str,
    role_cfg: Mapping[str, str] | None = None,
    *,
    raw_prompt: bool = False,
    mode: str = "workspace-write",
    prior_messages: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """Build OpenAI-style chat messages preserving a stable system message across turns."""
    cleaned = task_text.strip()
    prior = list(prior_messages or [])

    if prior:
        leading_system = next(
            (
                str(m.get("content") or "").strip()
                for m in prior
                if isinstance(m, dict) and m.get("role") == "system" and str(m.get("content") or "").strip()
            ),
            "",
        )
        messages: list[dict[str, str]] = []
        if leading_system:
            messages.append({"role": "system", "content": leading_system})
        elif not raw_prompt:
            messages.append({"role": "system", "content": build_system_prompt(role_cfg, mode=mode)})
        messages.extend(_trim_history_messages(prior))
        messages.append({"role": "user", "content": cleaned})
        return messages

    if raw_prompt:
        return [{"role": "user", "content": cleaned}]
    return [
        {"role": "system", "content": build_system_prompt(role_cfg, mode=mode)},
        {"role": "user", "content": cleaned},
    ]


def build_prompt(
    task_text: str,
    role_cfg: Mapping[str, str] | None = None,
    is_resume: bool = False,
    raw_prompt: bool = False,
    mode: str = "workspace-write",
) -> str:
    """Build the prompt sent to subagents, omitting boilerplate on resume or raw mode."""
    cleaned = task_text.strip()
    if is_resume or raw_prompt:
        return cleaned

    return f"{build_system_prompt(role_cfg, mode=mode)}\n\n---\n{cleaned}"
