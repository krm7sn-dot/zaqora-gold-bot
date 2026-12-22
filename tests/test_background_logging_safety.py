from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_background_task_logs_never_include_raw_exception_details():
    for path in (
        ROOT / "gold_bot" / "gold_bot.py",
        ROOT / "qawi_bot" / "signal_bot.py",
    ):
        source = path.read_text(encoding="utf-8")
        assert '_lg.error("background task failed (%s)", type(x.exception()).__name__)' in source
        assert '_lg.error("background task failed: %s", x.exception())' not in source


def test_gold_shadow_ai_logs_exception_type_without_provider_details():
    source = (ROOT / "gold_bot" / "gold_bot.py").read_text(encoding="utf-8")
    start = source.index("def _run_gold_market_ai(")
    end = source.index("def _append_gold_ai_report(", start)
    handler = source[start:end]
    assert 'logging.warning("Gold shadow market analysis unavailable (%s)", type(exc).__name__)' in handler
    assert "logging.exception(" not in handler
