from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_gold_broadcast_requires_independent_explicit_opt_in():
    env = (ROOT / "gold_bot" / ".env.example").read_text(encoding="utf-8")
    source = (ROOT / "gold_bot" / "gold_bot.py").read_text(encoding="utf-8")

    assert "GOLD_AUTO_SCANNER_ENABLED=0" in env
    assert "GOLD_BROADCAST_ENABLED=0" in env
    assert 'engine_env_get("GOLD_BROADCAST_ENABLED", "0", _ENGINE_ENV)' in source
    assert "if not BROADCAST_ENABLED:" in source
    assert 'Gold signal detected; broadcast is disabled by configuration.' in source

def test_gold_start_does_not_silently_subscribe_admin_chat():
    source = (ROOT / "gold_bot" / "gold_bot.py").read_text(encoding="utf-8")
    start = source[source.index("async def start("):source.index("async def on_button(", source.index("async def start("))]
    assert "SUBSCRIBERS.add(" not in start
    assert "toggle_radar" in source
