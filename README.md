# Zaqora Gold Bot

Standalone Telegram signal bot for XAU/USD.

## Scope
- Gold market analysis, signal engine, risk controls and Telegram delivery.
- Gold-specific configuration, persistence, provider routing and read-only cTrader support.
- Independent of Qawi/Forex and the former monorepo.

## Setup
1. Copy `gold_bot/.env.example` to `gold_bot/.env` and configure credentials locally.
2. Install: `python -m pip install -r requirements.txt`.
3. Test: `python -m pytest -q`.
4. Start manually: `python -m gold_bot.gold_bot`.

Keep tokens, API keys, local databases and runtime state out of Git. Live operation remains disabled unless explicitly configured.
