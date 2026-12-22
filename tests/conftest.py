"""Make repository packages importable during pytest collection.

The project is not installed as a wheel in CI. Keep the repository root on
sys.path so tests can import package modules consistently across pytest
invocation modes and Python versions.
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
project_root_text = str(PROJECT_ROOT)
if project_root_text not in sys.path:
    sys.path.insert(0, project_root_text)
