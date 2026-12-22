"""Cross-platform, thread-safe atomic JSON file replacement."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}


def _lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(os.fspath(path)))
    with _LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def atomic_write_json(
    path: str | Path,
    data: Any,
    *,
    indent: int | None = 2,
    separators: tuple[str, str] | None = None,
) -> None:
    """Serialize writers per destination and atomically replace its JSON file.

    Windows can reject simultaneous os.replace calls targeting the same file
    with WinError 5. A per-path process-local lock prevents that race. A short
    bounded retry also tolerates transient Windows file-scanner locks.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with _lock_for(target):
        temporary_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temporary_name = stream.name
                json.dump(
                    data,
                    stream,
                    ensure_ascii=False,
                    indent=indent,
                    separators=separators,
                )
                stream.flush()
                os.fsync(stream.fileno())

            for attempt in range(5):
                try:
                    os.replace(temporary_name, target)
                    temporary_name = None
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.01 * (attempt + 1))

            if os.name == "posix":
                os.chmod(target, 0o600)
        finally:
            if temporary_name is not None:
                try:
                    Path(temporary_name).unlink(missing_ok=True)
                except OSError:
                    pass
