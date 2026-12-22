import json
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from gold_bot import atomic_json


def test_gold_atomic_json_creates_parent_and_writes_round_trip(tmp_path):
    path = tmp_path / "nested" / "private" / "data.json"
    payload = {"CALL": "gold-sticker", "value": 12.5}

    atomic_json.atomic_write_json(path, payload)

    assert json.loads(path.read_text(encoding="utf-8")) == payload
    assert path.parent.is_dir()
    assert list(path.parent.glob(f".{path.name}.*.tmp")) == []


def test_gold_atomic_json_preserves_existing_file_on_replace_failure(
    tmp_path, monkeypatch
):
    path = tmp_path / "data.json"
    original = '{"previous": true}'
    path.write_text(original, encoding="utf-8")

    def fail_replace(_source, _target):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(atomic_json.os, "replace", fail_replace)

    with pytest.raises(OSError, match="simulated replace failure"):
        atomic_json.atomic_write_json(path, {"new": True})

    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob(f".{path.name}.*.tmp")) == []


def test_gold_atomic_json_cleans_temp_after_serialization_failure(tmp_path):
    path = tmp_path / "data.json"
    original = '{"previous": true}'
    path.write_text(original, encoding="utf-8")

    with pytest.raises(TypeError):
        atomic_json.atomic_write_json(
            path,
            {"invalid": object()},
        )

    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob(f".{path.name}.*.tmp")) == []


def test_gold_atomic_json_retries_permission_error(tmp_path, monkeypatch):
    path = tmp_path / "data.json"
    real_replace = os.replace
    attempts = []
    lock = threading.Lock()

    def intermittent_replace(source, target):
        with lock:
            attempts.append(1)
            current_attempt = len(attempts)

        if current_attempt < 3:
            raise PermissionError("simulated transient Windows lock")

        return real_replace(source, target)

    monkeypatch.setattr(atomic_json.os, "replace", intermittent_replace)
    monkeypatch.setattr(atomic_json.time, "sleep", lambda _delay: None)

    atomic_json.atomic_write_json(path, {"ready": True})

    assert json.loads(path.read_text(encoding="utf-8")) == {"ready": True}
    assert len(attempts) == 3
    assert list(tmp_path.glob(f".{path.name}.*.tmp")) == []


def test_gold_atomic_json_concurrent_writers_leave_valid_json(tmp_path):
    path = tmp_path / "concurrent" / "data.json"

    def write(index):
        atomic_json.atomic_write_json(
            path,
            {"index": index, "payload": [index] * 20},
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(32)))

    stored = json.loads(path.read_text(encoding="utf-8"))

    assert stored["index"] in range(32)
    assert stored["payload"] == [stored["index"]] * 20
    assert list(path.parent.glob(f".{path.name}.*.tmp")) == []


def test_gold_atomic_json_separates_locks_by_destination(tmp_path):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"

    first_lock = atomic_json._lock_for(first)
    second_lock = atomic_json._lock_for(second)

    assert first_lock is atomic_json._lock_for(first)
    assert second_lock is atomic_json._lock_for(second)
    assert first_lock is not second_lock


def test_gold_atomic_json_supports_custom_indent_and_separators(tmp_path):
    path = tmp_path / "formatted.json"

    atomic_json.atomic_write_json(
        path,
        {"a": 1, "b": 2},
        indent=None,
        separators=(",", ":"),
    )

    assert path.read_text(encoding="utf-8") == '{"a":1,"b":2}'


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions required")
def test_gold_atomic_json_file_is_private_on_posix(tmp_path):
    path = tmp_path / "private" / "data.json"

    atomic_json.atomic_write_json(path, {"private": True})

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
