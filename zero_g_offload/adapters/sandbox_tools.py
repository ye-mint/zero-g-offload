"""Mode-sandboxed local filesystem & shell tools for OpenAI-compatible HTTP/Ollama adapters."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ..io_utils import atomic_write_text
from ..runner import run_process_with_idle_timeout

_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".zero-g-logs"}
_MAX_READ_CHARS = 24_000
_MAX_CMD_CHARS = 12_000
_MAX_GREP_FILE_BYTES = 1 * 1024 * 1024


class SandboxContext:
    """Enforces path, secret-file, and permission boundaries for built-in HTTP agent tools."""

    def __init__(
        self,
        workdir: Path,
        mode: str = "workspace-write",
        add_dirs: list[str] | None = None,
        env: dict[str, str] | None = None,
        cancel_event: Any = None,
    ) -> None:
        self.workdir = workdir.resolve()
        self.mode = mode if mode in ("read-only", "workspace-write", "danger-full-access") else "workspace-write"
        extras = [Path(d).resolve() for d in (add_dirs or []) if str(d).strip()]
        self.allowed_roots = [self.workdir, *extras]
        self.env = dict(env or os.environ)
        self.cancel_event = cancel_event

    def cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def resolve_path(self, raw_path: str, *, for_write: bool) -> Path:
        clean = (raw_path or ".").strip() or "."
        candidate = Path(clean)
        target = candidate.resolve() if candidate.is_absolute() else (self.workdir / candidate).resolve()

        name_lower = target.name.lower()
        if (name_lower == ".env" or name_lower.startswith(".env.")) and name_lower != ".env.example":
            raise PermissionError("禁止访问敏感密钥文件 (.env)")

        if for_write and self.mode == "read-only":
            raise PermissionError("当前为 read-only 模式，禁止修改或创建文件")

        if self.mode in ("read-only", "workspace-write"):
            if not any(target == root or root in target.parents for root in self.allowed_roots):
                raise PermissionError(f"路径越界（不在允许的工作目录内）: {raw_path}")

        return target


_READ_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and directories relative to the authorized working directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative directory path (default '.')."},
                    "max_entries": {"type": "integer", "description": "Maximum entries to return (default 200)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file with 1-based line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path relative to workdir."},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default 250)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_search",
            "description": "Search UTF-8 text files under path for a regex or literal pattern.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex or literal search pattern."},
                    "path": {"type": "string", "description": "Relative file or directory (default '.')."},
                    "max_hits": {"type": "integer", "description": "Maximum matching lines (default 60)."},
                },
                "required": ["pattern"],
            },
        },
    },
]

_WRITE_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write or overwrite a UTF-8 file inside the authorized workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path."},
                    "content": {"type": "string", "description": "Full UTF-8 file content."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "replace_in_file",
            "description": "Replace exact matching text inside an existing UTF-8 file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path."},
                    "target": {"type": "string", "description": "Exact existing text to replace."},
                    "replacement": {"type": "string", "description": "Replacement text."},
                },
                "required": ["path", "target", "replacement"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a shell command (tests, build, lint) inside the working directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command line to run."},
                    "timeout_sec": {"type": "integer", "description": "Timeout in seconds (1-120, default 60)."},
                },
                "required": ["command"],
            },
        },
    },
]


def get_openai_tools_schema(mode: str) -> list[dict[str, Any]]:
    """Return OpenAI function-calling tool definitions permitted for mode."""
    if mode == "read-only":
        return list(_READ_TOOLS_SCHEMA)
    return [*_READ_TOOLS_SCHEMA, *_WRITE_TOOLS_SCHEMA]


def _rel_display(target: Path, workdir: Path) -> str:
    try:
        return target.relative_to(workdir).as_posix() or "."
    except ValueError:
        return target.as_posix()


def _truncate_chars(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n... [truncated {len(text) - limit} chars]"


def _tool_list_dir(ctx: SandboxContext, args: dict[str, Any]) -> str:
    target = ctx.resolve_path(str(args.get("path") or "."), for_write=False)
    if not target.exists():
        return f"Error: directory does not exist: {target}"
    if not target.is_dir():
        return f"Error: path is not a directory: {target}"
    max_entries = max(1, min(500, int(args.get("max_entries") or 200)))
    entries: list[str] = []
    for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if item.name in _SKIP_DIRS:
            continue
        suffix = "/" if item.is_dir() else ""
        entries.append(f"{item.name}{suffix}")
        if len(entries) >= max_entries:
            entries.append(f"... [limit {max_entries} entries reached]")
            break
    return "\n".join(entries) if entries else "(empty directory)"


def _tool_read_file(ctx: SandboxContext, args: dict[str, Any]) -> str:
    raw_path = str(args.get("path") or "")
    target = ctx.resolve_path(raw_path, for_write=False)
    if not target.is_file():
        return f"Error: file does not exist: {raw_path}"
    start_line = max(1, int(args.get("start_line") or 1))
    end_line = max(start_line, int(args.get("end_line") or (start_line + 249)))
    text = target.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    selected = lines[start_line - 1 : end_line]
    numbered = [f"{idx}: {line}" for idx, line in enumerate(selected, start=start_line)]
    header = f"# {_rel_display(target, ctx.workdir)} (lines {start_line}-{min(end_line, len(lines))} of {len(lines)})"
    return _truncate_chars(header + "\n" + "\n".join(numbered), _MAX_READ_CHARS)


def _grep_files(ctx: SandboxContext, target: Path) -> Iterator[Path]:
    """Walk lazily so cancellation and the hit limit stop directory traversal."""
    if target.is_file():
        yield target
        return
    for root_str, dirnames, filenames in os.walk(target):
        if ctx.cancelled():
            return
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        root_path = Path(root_str)
        for fname in sorted(filenames):
            lower = fname.lower()
            if (lower == ".env" or lower.startswith(".env.")) and lower != ".env.example":
                continue
            yield root_path / fname


def _tool_grep_search(ctx: SandboxContext, args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        return "Error: pattern cannot be empty"
    target = ctx.resolve_path(str(args.get("path") or "."), for_write=False)
    if not target.exists():
        return f"Error: path does not exist: {target}"
    max_hits = max(1, min(200, int(args.get("max_hits") or 60)))
    try:
        regex = re.compile(pattern)
    except re.error:
        regex = re.compile(re.escape(pattern))

    hits: list[str] = []
    for fpath in _grep_files(ctx, target):
        if ctx.cancelled():
            return "Cancelled"
        try:
            safe_file = ctx.resolve_path(str(fpath), for_write=False)
        except PermissionError:
            continue
        try:
            if not safe_file.is_file() or safe_file.stat().st_size > _MAX_GREP_FILE_BYTES:
                continue
            chunk = safe_file.read_bytes()
        except OSError:
            continue
        if b"\x00" in chunk[:2048]:
            continue
        content = chunk.decode("utf-8", errors="replace")
        rel = _rel_display(fpath, ctx.workdir)
        for lineno, line in enumerate(content.splitlines(), start=1):
            if regex.search(line):
                hits.append(f"{rel}:{lineno}: {line[:240]}")
                if len(hits) >= max_hits:
                    hits.append(f"... [limit {max_hits} hits reached]")
                    return _truncate_chars("\n".join(hits), _MAX_READ_CHARS)
    return _truncate_chars("\n".join(hits), _MAX_READ_CHARS) if hits else "(no matches)"


def _tool_write_file(ctx: SandboxContext, args: dict[str, Any]) -> str:
    raw_path = str(args.get("path") or "")
    target = ctx.resolve_path(raw_path, for_write=True)
    content = str(args.get("content") or "")
    atomic_write_text(target, content)
    return f"OK: wrote {len(content)} chars to {_rel_display(target, ctx.workdir)}"


def _tool_replace_in_file(ctx: SandboxContext, args: dict[str, Any]) -> str:
    raw_path = str(args.get("path") or "")
    target_path = ctx.resolve_path(raw_path, for_write=True)
    if not target_path.is_file():
        return f"Error: file does not exist: {raw_path}"
    old = str(args.get("target") or "")
    new = str(args.get("replacement") or "")
    if not old:
        return "Error: target string cannot be empty"
    text = target_path.read_text(encoding="utf-8", errors="replace")
    count = text.count(old)
    if count == 0:
        return f"Error: target text not found in {_rel_display(target_path, ctx.workdir)}"
    updated = text.replace(old, new)
    atomic_write_text(target_path, updated)
    return f"OK: replaced {count} occurrence(s) in {_rel_display(target_path, ctx.workdir)}"


def _tool_run_command(ctx: SandboxContext, args: dict[str, Any]) -> str:
    if ctx.mode == "read-only":
        raise PermissionError("当前为 read-only 模式，禁止执行命令")
    command = str(args.get("command") or "").strip()
    if not command:
        return "Error: command cannot be empty"
    timeout_sec = max(1, min(120, int(args.get("timeout_sec") or 60)))
    if os.name == "nt":
        cmd = ["powershell", "-NoProfile", "-Command", command]
    else:
        cmd = ["/bin/sh", "-c", command]
    exit_code, raw_stdout, raw_stderr, timeout_reason = run_process_with_idle_timeout(
        cmd,
        input_bytes=b"",
        cwd=ctx.workdir,
        env=ctx.env,
        timeout_sec=timeout_sec,
        idle_timeout_sec=timeout_sec,
        cancel_event=ctx.cancel_event,
    )
    parts = [f"exit_code={exit_code}"]
    if timeout_reason:
        parts.append(f"timeout_reason={timeout_reason}")
    if raw_stdout.strip():
        parts.append("stdout:\n" + raw_stdout.strip())
    if raw_stderr.strip():
        parts.append("stderr:\n" + raw_stderr.strip())
    return _truncate_chars("\n".join(parts), _MAX_CMD_CHARS)


def execute_sandbox_tool(
    ctx: SandboxContext,
    name: str,
    raw_arguments: str | dict[str, Any] | None,
) -> str:
    """Safely parse arguments and run a single mode-sandboxed tool call."""
    if ctx.cancelled():
        return "Cancelled"
    if isinstance(raw_arguments, dict):
        args = raw_arguments
    elif isinstance(raw_arguments, str) and raw_arguments.strip():
        try:
            parsed = json.loads(raw_arguments)
            args = parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError as exc:
            return f"Error: invalid JSON arguments for {name}: {exc}"
    else:
        args = {}

    dispatch = {
        "list_dir": _tool_list_dir,
        "read_file": _tool_read_file,
        "grep_search": _tool_grep_search,
        "write_file": _tool_write_file,
        "replace_in_file": _tool_replace_in_file,
        "run_command": _tool_run_command,
    }
    fn = dispatch.get(name)
    if fn is None:
        return f"Error: unknown tool '{name}'"
    try:
        return fn(ctx, args)
    except (PermissionError, OSError, ValueError) as exc:
        return f"Error: {exc}"
