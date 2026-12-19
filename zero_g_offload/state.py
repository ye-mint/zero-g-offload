"""Lightweight JSON state store binding logical task names to dsh session IDs."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .io_utils import atomic_write_text, file_lock


class TaskStateStore:
    """Persist task-name -> session_id mappings under a working directory."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = state_path

    def _read_raw(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {"version": 1, "tasks": {}}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"version": 1, "tasks": {}}
        if not isinstance(data, dict) or not isinstance(data.get("tasks"), dict):
            return {"version": 1, "tasks": {}}
        return data

    def _write_raw(self, data: dict[str, Any]) -> None:
        atomic_write_text(
            self.state_path,
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        )

    def get(self, task_name: str) -> dict[str, Any] | None:
        """Return stored state for task_name, or None if not registered."""
        return self._read_raw()["tasks"].get(task_name)

    def list_tasks(self) -> dict[str, dict[str, Any]]:
        """Return all stored task records keyed by task_name."""
        return dict(self._read_raw()["tasks"])

    def upsert_session(
        self,
        task_name: str,
        session_id: str,
        role: str,
        mode: str,
        last_log: str,
    ) -> dict[str, Any]:
        """Persist session_id immediately when observed so interrupted runs remain resumable."""
        with file_lock(self.state_path):
            data = self._read_raw()
            prev = data["tasks"].get(task_name, {})
            entry = {
                "session_id": session_id or prev.get("session_id"),
                "role": role,
                "mode": mode,
                "turns": int(prev.get("turns", 0)),
                "status": "running",
                "last_log": last_log,
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            }
            data["tasks"][task_name] = entry
            self._write_raw(data)
            return entry

    def record_run(
        self,
        task_name: str,
        session_id: str | None,
        role: str,
        mode: str,
        status: str,
        last_log: str,
    ) -> dict[str, Any]:
        """Insert or update a task entry after a run or resume invocation."""
        with file_lock(self.state_path):
            data = self._read_raw()
            prev = data["tasks"].get(task_name, {})
            turns = int(prev.get("turns", 0)) + 1
            entry = {
                "session_id": session_id or prev.get("session_id"),
                "role": role,
                "mode": mode,
                "turns": turns,
                "status": status,
                "last_log": last_log,
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            }
            data["tasks"][task_name] = entry
            self._write_raw(data)
            return entry
