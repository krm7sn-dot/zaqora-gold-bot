from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _tracker_paths(env: dict[str, str], root: Path) -> tuple[Path, Path]:
    script = """
import sys
from pathlib import Path

repo = Path(sys.argv[1])
config_root = Path(sys.argv[2])
sys.path.insert(0, str(repo))

import gold_bot.config as gold_config
import qawi_bot.config as qawi_config
gold_config.GOLD_ENV_FILE = config_root / "gold_bot" / ".env"
qawi_config.QAWI_ENV_FILE = config_root / "qawi_bot" / ".env"

from gold_bot import signal_tracker as gold
from qawi_bot import signal_tracker as forex

print(gold.DB_PATH)
print(forex.DB_PATH)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(ROOT), str(root)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    lines = result.stdout.splitlines()
    assert len(lines) == 2, result.stdout
    return Path(lines[0]), Path(lines[1])


def test_standalone_trackers_ignore_legacy_shared_database_override(tmp_path):
    legacy_db = tmp_path / "trades_history.db"
    sentinel = b"existing user database must remain untouched"
    legacy_db.write_bytes(sentinel)

    env = os.environ.copy()
    for key in (
        "ZAQORA_UNIFIED_MODE",
        "GOLD_SIGNAL_DB_PATH",
        "QAWI_SIGNAL_DB_PATH",
    ):
        env.pop(key, None)
    env["SIGNAL_DB_PATH"] = str(legacy_db)
    env["TRADING_BOTS_DISABLE_TRACKER_RESUME"] = "1"

    gold_db, forex_db = _tracker_paths(env, tmp_path / "empty-config")

    assert gold_db == (ROOT / "gold_bot" / "data" / "signals.sqlite3").resolve()
    assert forex_db == (ROOT / "qawi_bot" / "data" / "signals.sqlite3").resolve()
    assert gold_db != forex_db
    assert legacy_db.read_bytes() == sentinel


def test_standalone_trackers_honor_engine_specific_database_overrides(tmp_path):
    env = os.environ.copy()
    for key in ("ZAQORA_UNIFIED_MODE", "SIGNAL_DB_PATH"):
        env.pop(key, None)
    env["GOLD_SIGNAL_DB_PATH"] = str(tmp_path / "gold" / "signals.sqlite3")
    env["QAWI_SIGNAL_DB_PATH"] = str(tmp_path / "forex" / "signals.sqlite3")
    env["TRADING_BOTS_DISABLE_TRACKER_RESUME"] = "1"

    gold_db, forex_db = _tracker_paths(env, tmp_path / "empty-config")

    assert gold_db == (tmp_path / "gold" / "signals.sqlite3").resolve()
    assert forex_db == (tmp_path / "forex" / "signals.sqlite3").resolve()
    assert gold_db != forex_db
