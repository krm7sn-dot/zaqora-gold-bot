"""Shared, dependency-free dotenv defaults parser."""
from __future__ import annotations

from collections.abc import MutableMapping
from pathlib import Path


def add_env_file_defaults(path: Path, values: MutableMapping[str, str]) -> None:
    """Fill missing keys from a simple dotenv file without mutating process env."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            values.setdefault(key, value.strip().strip('"').strip("'"))
