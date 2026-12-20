"""Atomic file writes and cross-platform file locking helpers."""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


def ensure_log_dir(log_dir: Path) -> Path:
    """Create log_dir and auto-drop a self-ignoring .gitignore inside .zero-g-logs/."""
    log_dir.mkdir(parents=True, exist_ok=True)
    if log_dir.name == ".zero-g-logs":
        gi_path = log_dir / ".gitignore"
        if not gi_path.exists():
            try:
                gi_path.write_text("*\n", encoding="utf-8")
            except OSError:
                pass
    return log_dir


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
) -> None:
    """Write text atomically via a sibling temp file + os.replace with transient Windows retries."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp_path = path.with_name(tmp_name)
    try:
        with tmp_path.open("w", encoding=encoding, newline="") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass

        for attempt in range(5):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02 * (attempt + 1))
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


@contextmanager
def file_lock(target_path: Path, timeout: float = 5.0) -> Iterator[None]:
    """Cross-platform advisory file lock using a sibling .lock file."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target_path.with_name(f"{target_path.name}.lock")
    deadline = time.monotonic() + max(0.1, timeout)

    with lock_path.open("a+b") as fh:
        # Ensure at least 1 byte exists for msvcrt.locking on Windows.
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()

        acquired = False
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"等待文件锁超时: {lock_path}")
                    time.sleep(0.015)
            try:
                yield
            finally:
                if acquired:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"等待文件锁超时: {lock_path}")
                    time.sleep(0.015)
            try:
                yield
            finally:
                if acquired:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
