from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "gold_bot" / "gold_bot.py").read_text(encoding="utf-8")


def test_polling_only_requires_dry_run_and_does_not_start_workers():
    main = SOURCE[SOURCE.index("def main() -> None:"):SOURCE.index('if __name__ == "__main__":')]
    assert 'elif _telegram_polling_only() and not _unified_dry_run_enabled()' in main
    assert 'elif _unified_dry_run_enabled() and not _telegram_polling_only()' in main
    assert 'elif not _telegram_polling_only():\n        SafetyGate.require_polling()' in main
    post_init = SOURCE[SOURCE.index("async def post_init"):SOURCE.index("async def post_shutdown")]
    assert 'if _unified_dry_run_enabled()' in post_init
    assert 'start_tracker()' in post_init


def test_polling_only_timeframe_text_is_acknowledged_without_market_analysis():
    import ast

    tree = ast.parse(SOURCE)
    function = next(
        node for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "save_custom_media"
    )
    handler = ast.get_source_segment(SOURCE, function)
    text_start = handler.index("t = update.message.text.strip()")
    guard = handler.index("if _telegram_polling_only():", text_start)
    next_live_path = handler.index('if t == "📰 أخبار أربيل":', guard)
    polling_branch = handler[guard:next_live_path]
    assert "if t in tf_buttons:" in polling_branch
    assert "reply_text(" in polling_branch
    assert "return" in polling_branch
    assert "analyze_gold(" not in polling_branch
    assert "لم يتم جلب بيانات السوق أو تحليلها" in polling_branch


def test_polling_only_health_and_callback_return_before_live_paths():
    callback = SOURCE[SOURCE.index("async def on_button"):SOURCE.index("async def health_cmd")]
    health = SOURCE[SOURCE.index("async def health_cmd"):SOURCE.index("async def stats_cmd")]
    assert callback.index("if _telegram_polling_only():") < callback.index("SafetyGate.require_telegram_send()")
    assert "تم استلام ضغط الزر" in callback
    assert health.index("if _telegram_polling_only():") < health.index("validate_risk_config(")
    assert "التحليل والإشارات: محظورة" in health
