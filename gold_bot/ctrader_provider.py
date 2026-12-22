"""Isolated read-only cTrader Trendbar provider for the standalone Gold bot.

The Twisted client runs in a fresh child process per request. Twisted's global
reactor is not restartable, so process isolation provides deterministic cleanup
and permits the long-running Telegram application to request candles repeatedly.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Mapping

from gold_bot.provider import DEFAULT_PROVIDER_COORDINATOR, ProviderCoordinator
from gold_bot.safety import SafetyGate


GOLD_TO_CTRADER_TIMEFRAME = {
    "1min": "M1",
    "5min": "M5",
    "15min": "M15",
    "30min": "M30",
    "1h": "H1",
    "4h": "H4",
    "1day": "D1",
    "1week": "W1",
    "1month": "MN1",
    # Existing Gold internals also use these equivalent aliases.
    "1m": "M1",
    "5m": "M5",
    "15m": "M15",
    "30m": "M30",
    "1H": "H1",
    "4H": "H4",
    "1d": "D1",
    "1w": "W1",
    "1M": "MN1",
}
_PERIOD_SECONDS = {
    "M1": 60, "M5": 300, "M15": 900, "M30": 1800,
    "H1": 3600, "H4": 14400, "D1": 86400,
    "W1": 604800, "MN1": 2592000,
}
_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


class CTraderConfigurationError(ValueError):
    """Missing or unsafe Demo cTrader configuration."""


class CTraderTransportError(OSError):
    """A safe-to-log cTrader connection or protocol failure."""


class _SafeWorkerError(RuntimeError):
    """Worker failure text is authored locally and contains no credentials."""


@dataclass(frozen=True)
class CTraderRuntimeConfig:
    client_id: str
    client_secret: str
    access_token: str
    account_id: int

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None):
        env = os.environ if environ is None else environ
        if str(env.get("CTRADER_ENV", "demo")).strip().lower() != "demo":
            raise CTraderConfigurationError("Only CTRADER_ENV=demo is supported.")
        if str(env.get("CTRADER_READ_ONLY", "1")).strip().lower() not in {"1", "true", "yes", "on"}:
            raise CTraderConfigurationError("CTRADER_READ_ONLY must remain enabled.")
        client_id = str(env.get("CTRADER_CLIENT_ID", "")).strip()
        client_secret = str(env.get("CTRADER_CLIENT_SECRET", "")).strip()
        access_token = str(env.get("CTRADER_ACCESS_TOKEN", "")).strip()
        account_raw = str(env.get("CTRADER_ACCOUNT_ID", "")).strip()
        if not all((client_id, client_secret, access_token, account_raw.isdigit())):
            raise CTraderConfigurationError(
                "CTRADER_CLIENT_ID, CTRADER_CLIENT_SECRET, CTRADER_ACCESS_TOKEN and numeric CTRADER_ACCOUNT_ID are required."
            )
        account_id = int(account_raw)
        if account_id <= 0:
            raise CTraderConfigurationError("CTRADER_ACCOUNT_ID must be positive.")
        return cls(client_id, client_secret, access_token, account_id)


def map_gold_timeframe(timeframe: str) -> str:
    """Map one supported Gold interval to its exact cTrader enum name."""
    try:
        return GOLD_TO_CTRADER_TIMEFRAME[str(timeframe)]
    except KeyError:
        raise ValueError(f"Unsupported Gold timeframe for cTrader: {timeframe}") from None


def _run_worker(config: CTraderRuntimeConfig, period: str, count: int, *, timeout: float = 35.0) -> list[dict]:
    # Deliberately omit refresh_token: an expired access token must fail and
    # allow the caller to use Twelve Data. This path never rotates or persists it.
    payload = {
        "config": {
            "client_id": config.client_id,
            "client_secret": config.client_secret,
            "access_token": config.access_token,
            "account_id": config.account_id,
        },
        "period": period,
        "count": int(count),
    }
    child_environment = os.environ.copy()
    # Do not propagate the refresh token (or unrelated bot/API credentials)
    # into the disposable worker. It only receives the access credentials
    # explicitly supplied in the JSON payload above.
    for secret_name in (
        "CTRADER_REFRESH_TOKEN", "GOLD_BOT_TOKEN", "BOT_TOKEN",
        "TD_API_KEY", "TWELVE_DATA_API_KEY", "GEMINI_API_KEY",
    ):
        child_environment.pop(secret_name, None)
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "gold_bot.ctrader_provider", "--worker"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=timeout,
            cwd=str(_REPOSITORY_ROOT),
            env=child_environment,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise CTraderTransportError("cTrader read-only worker timed out.") from None
    except OSError as exc:
        raise CTraderTransportError(
            f"cTrader read-only worker could not start ({type(exc).__name__})."
        ) from None

    try:
        result = json.loads(completed.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise CTraderTransportError(
            f"cTrader read-only worker returned invalid output (exit {completed.returncode})."
        ) from None
    if completed.returncode != 0 or not isinstance(result, dict) or not result.get("ok"):
        reason = result.get("error") if isinstance(result, dict) else None
        raise CTraderTransportError(str(reason or f"cTrader worker failed (exit {completed.returncode}).")[:240])
    bars = result.get("bars")
    if not isinstance(bars, list) or not bars:
        raise CTraderTransportError("cTrader returned no Trendbars.")
    return bars


def fetch_ctrader_trendbars(
    timeframe: str,
    count: int = 70,
    *,
    environ: Mapping[str, str] | None = None,
    coordinator: ProviderCoordinator | None = None,
    worker=None,
) -> list[dict]:
    """Fetch a complete read-only Demo Trendbar set through the guarded provider boundary."""
    if isinstance(count, bool) or int(count) < 20 or int(count) > 500:
        raise ValueError("cTrader Trendbar count must be between 20 and 500.")
    SafetyGate.require_market_data(environ=environ)
    period = map_gold_timeframe(timeframe)
    config = CTraderRuntimeConfig.from_env(environ)
    execute = worker or _run_worker
    selected = coordinator or DEFAULT_PROVIDER_COORDINATOR
    return selected.run(
        "ctrader",
        lambda: execute(config, period, int(count)),
    )


def _worker_failure(failure) -> str:
    value = getattr(failure, "value", failure)
    if isinstance(value, _SafeWorkerError):
        return str(value)[:240]
    code = getattr(value, "errorCode", getattr(value, "error_code", ""))
    if code:
        return f"cTrader rejected read-only request ({str(code)[:100]})."
    return f"cTrader read-only request failed ({type(value).__name__})."


def _worker_trendbar_to_candle(bar, digits: int) -> dict:
    from decimal import Decimal, ROUND_HALF_UP

    scale = Decimal(100000)
    low_raw = int(bar.low)
    raw = {
        "open": Decimal(low_raw + int(bar.deltaOpen)) / scale,
        "high": Decimal(low_raw + int(bar.deltaHigh)) / scale,
        "low": Decimal(low_raw) / scale,
        "close": Decimal(low_raw + int(bar.deltaClose)) / scale,
    }
    quantum = Decimal(1).scaleb(-int(digits))
    prices = {
        key: float(value.quantize(quantum, rounding=ROUND_HALF_UP))
        for key, value in raw.items()
    }
    stamp = datetime.fromtimestamp(
        int(bar.utcTimestampInMinutes) * 60, tz=timezone.utc
    )
    # Explicit UTC is essential: the shared normalizer interprets naive
    # timestamps as Baghdad wall time.
    return {
        "datetime": stamp.isoformat().replace("+00:00", "Z"),
        **prices,
        "volume": int(bar.volume),
        "volume_source": "ctrader_tick_volume",
    }


def _worker_validate_bars(bars: list[dict], count: int) -> list[dict]:
    minimum = min(20, int(count))
    if len(bars) < minimum:
        raise ValueError(
            f"cTrader history too short: expected at least {minimum}, received {len(bars)}."
        )
    ordered = sorted(bars, key=lambda item: item["datetime"])
    if len({item["datetime"] for item in ordered}) != len(ordered):
        raise ValueError("cTrader history contains duplicate timestamps.")
    for candle in ordered:
        if any(candle.get(key) is None for key in ("open", "high", "low", "close", "volume")):
            raise ValueError("cTrader history contains incomplete OHLCV data.")
        if candle["high"] < max(candle["open"], candle["close"], candle["low"]):
            raise ValueError("cTrader candle has an invalid high.")
        if candle["low"] > min(candle["open"], candle["close"], candle["high"]):
            raise ValueError("cTrader candle has an invalid low.")
    return ordered


def _worker_fetch(payload: dict) -> dict:
    # Imports happen only in the disposable child process and only for a
    # request which has already passed SafetyGate in the parent process.
    from ctrader_open_api import Client, Protobuf, TcpProtocol, EndPoints
    from ctrader_open_api.messages.OpenApiMessages_pb2 import (
        ProtoOAApplicationAuthReq, ProtoOAApplicationAuthRes,
        ProtoOAAccountAuthReq, ProtoOAAccountAuthRes,
        ProtoOASymbolsListReq, ProtoOASymbolsListRes,
        ProtoOAGetTrendbarsReq, ProtoOAGetTrendbarsRes,
    )
    from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOATrendbarPeriod
    from twisted.internet import reactor

    config = payload["config"]
    period = str(payload["period"])
    count = int(payload["count"])
    if period not in _PERIOD_SECONDS:
        raise ValueError("Unsupported cTrader Trendbar period.")
    client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
    result = {"ok": False}
    finished = [False]

    def shutdown(value=None):
        if finished[0]:
            return value
        finished[0] = True
        try:
            stopping = client.stopService()
        except Exception:
            stopping = None

        def stop_reactor(item=None):
            if reactor.running:
                reactor.callLater(0, reactor.stop)
            return item

        if hasattr(stopping, "addBoth"):
            stopping.addBoth(stop_reactor)
        else:
            stop_reactor()
        return value

    def send(message):
        return client.send(message, responseTimeoutInSeconds=15)

    def validate_response(envelope, expected, stage):
        item = Protobuf.extract(envelope)
        if type(item).__name__ in {"ProtoOAErrorRes", "ProtoErrorRes"}:
            code = getattr(item, "errorCode", "UNKNOWN")
            raise _SafeWorkerError(f"cTrader {stage} rejected ({str(code)[:100]}).")
        if not isinstance(item, expected):
            raise RuntimeError(f"Unexpected cTrader {stage} response.")
        return item

    def connected(_client):
        request = ProtoOAApplicationAuthReq()
        request.clientId = config["client_id"]
        request.clientSecret = config["client_secret"]
        deferred = send(request)

        def application_auth(envelope):
            validate_response(envelope, ProtoOAApplicationAuthRes, "application authentication")
            account = ProtoOAAccountAuthReq()
            account.ctidTraderAccountId = int(config["account_id"])
            account.accessToken = config["access_token"]
            return send(account)

        def account_auth(envelope):
            validate_response(envelope, ProtoOAAccountAuthRes, "account authentication")
            return envelope

        def symbols_request(_envelope):
            request_symbols = ProtoOASymbolsListReq()
            request_symbols.ctidTraderAccountId = int(config["account_id"])
            return send(request_symbols)

        def trendbars_request(envelope):
            symbols = validate_response(envelope, ProtoOASymbolsListRes, "symbol lookup")
            matches = [
                item for item in symbols.symbol
                if "".join(ch for ch in str(getattr(item, "symbolName", "")).upper() if ch.isalnum())
                in {"XAUUSD", "GOLD"}
            ]
            if len(matches) != 1:
                raise RuntimeError(
                    f"Expected one XAUUSD/GOLD symbol in cTrader Demo; found {len(matches)}."
                )
            symbol = matches[0]
            request_bars = ProtoOAGetTrendbarsReq()
            request_bars.ctidTraderAccountId = int(config["account_id"])
            request_bars.symbolId = int(symbol.symbolId)
            request_bars.period = ProtoOATrendbarPeriod.Value(period)
            request_bars.count = count
            current = time.time()
            request_bars.toTimestamp = int(current * 1000)
            request_bars.fromTimestamp = int(
                (current - count * _PERIOD_SECONDS[period] * 2) * 1000
            )
            return send(request_bars).addCallback(
                lambda response: store_bars(response, int(getattr(symbol, "digits", 5)))
            )

        def store_bars(envelope, digits):
            response = validate_response(envelope, ProtoOAGetTrendbarsRes, "Trendbar retrieval")
            bars = [
                _worker_trendbar_to_candle(item, digits)
                for item in response.trendbar
            ]
            result["bars"] = _worker_validate_bars(bars, count)
            result["ok"] = True
            return result

        deferred.addCallback(application_auth)
        deferred.addCallback(account_auth)
        deferred.addCallback(symbols_request)
        deferred.addCallback(trendbars_request)
        deferred.addErrback(lambda failure: (result.update({"error": _worker_failure(failure)}) or None))
        deferred.addBoth(shutdown)

    client.setConnectedCallback(connected)
    client.setDisconnectedCallback(
        lambda _client, reason: (
            result.update({"error": "cTrader connection closed before Trendbars completed."}),
            shutdown(),
        ) if not finished[0] else None
    )
    try:
        client.startService()
        reactor.run()
    finally:
        if not finished[0]:
            shutdown()
            if reactor.running:
                reactor.callLater(0, reactor.stop)
    return result


def _worker_main() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("Invalid worker request.")
        result = _worker_fetch(payload)
    except Exception as exc:
        result = {
            "ok": False,
            "error": f"cTrader worker failed ({type(exc).__name__}).",
        }
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result.get("ok") else 2


if __name__ == "__main__" and "--worker" in sys.argv:
    raise SystemExit(_worker_main())
