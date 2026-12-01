"""Prompt assembly for subagent collaboration protocol and role instructions."""

from __future__ import annotations

from typing import Mapping

PROTOCOL_PREFIX = """[子代理协作协议]
你是上级主代理委派的执行子代理。请严格在当前工作目录内细化并落实以下任务：
1. 不要修改与当前任务无关的目录，也不要擅自新建 `对话XX` 序列文件夹。
2. 若当前权限允许修改文件，完成后务必自行运行相关测试或命令验证结果。
3. 为节省主代理上下文 Token，最终回复请保持精简结构化，仅包含：
   - 完成摘要
   - 改动文件
   - 自测结果
   - 遗留问题（如无则写“无”）"""


def build_prompt(
    task_text: str,
    role_cfg: Mapping[str, str] | None = None,
    is_resume: bool = False,
    raw_prompt: bool = False,
) -> str:
    """Build the prompt sent to dsh, omitting boilerplate on resume or raw mode."""
    cleaned = task_text.strip()
    if is_resume or raw_prompt:
        return cleaned

    sections = [PROTOCOL_PREFIX]
    if role_cfg and role_cfg.get("instructions", "").strip():
        sections.append(f"[角色职责]\n{role_cfg['instructions'].strip()}")
    sections.append(f"---\n{cleaned}")
    return "\n\n".join(sections)
