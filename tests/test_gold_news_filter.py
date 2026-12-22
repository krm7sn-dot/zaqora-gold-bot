from pathlib import Path

from gold_bot import news_filter


def test_save_seen_breaking_logs_write_failure_without_name_error(
    monkeypatch, tmp_path, caplog
):
    blocked_parent = tmp_path / "not-a-directory"
    blocked_parent.write_text("occupied", encoding="utf-8")
    monkeypatch.setattr(
        news_filter,
        "_SEEN_BREAKING_PATH",
        str(blocked_parent / "seen_breaking.json"),
    )

    news_filter._save_seen_breaking([{"id": "breaking-1"}])

    assert "Could not save seen-news cache" in caplog.text
    assert "NameError" not in caplog.text
