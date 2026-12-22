#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
exec python -m gold_bot.gold_bot
