"""Shared synchronous provider protection for Twelve Data and Gemini.

The coordinator is process-local: it bounds request rate, coalesces identical
concurrent/recent requests, and opens a per-provider circuit after repeated
failures. It never logs credentials or request payloads.
"""
from __future__ import annotations

from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from typing import Any
from collections.abc import Mapping

from gold_bot.config import current_engine_environment
from gold_bot.safety import SafetyGate


_TRANSIENT_HTTP_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
_DIAGNOSTIC_GET_SCOPE: ContextVar[bool] = ContextVar("diagnostic_get_scope", default=False)


_PROVIDER_ENVIRONMENT: ContextVar[Mapping[str, str] | None] = ContextVar(
    "gold_provider_environment", default=None
)


@contextmanager
def provider_environment_scope(environ: Mapping[str, str]):
    """Apply an immutable caller config snapshot to provider SafetyGate checks."""
    token = _PROVIDER_ENVIRONMENT.set(environ)
    try:
        yield
    finally:
        _PROVIDER_ENVIRONMENT.reset(token)


@contextmanager
def diagnostic_readonly_get_scope():
    """Temporarily authorize exact read-only GET endpoints used by Gold diagnostics.

    This context-local capability does not modify UNIFIED_DRY_RUN, process
    environment, or SafetyGate configuration. It is unavailable to Gemini,
    Telegram, order execution, other hosts/paths, and non-GET requests.
    """
    token = _DIAGNOSTIC_GET_SCOPE.set(True)
    try:
        yield
    finally:
        _DIAGNOSTIC_GET_SCOPE.reset(token)


def _diagnostic_get_allowed(provider: str, request: urllib.request.Request) -> bool:
    expected_hosts = {
        "twelve_data": ("api.twelvedata.com", "/time_series"),
        "economic_calendar": ("nfs.faireconomy.media", "/ff_calendar_thisweek.json"),
        "market_news": ("news.google.com", "/rss/search"),
    }
    try:
        parsed = urlsplit(request.full_url)
        host_is_valid = (
            parsed.scheme == "https"
            and provider in expected_hosts
            and parsed.hostname == expected_hosts[provider][0]
            and parsed.path == expected_hosts[provider][1]
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
        )
    except ValueError:
        host_is_valid = False
    return (
        _DIAGNOSTIC_GET_SCOPE.get()
        and host_is_valid
        and provider in expected_hosts
        and request.get_method().upper() == "GET"
        and request.data is None
    )


def _counts_toward_provider_circuit(exc: BaseException) -> bool:
    """Count network failures and transient HTTP statuses, not client errors."""
    if isinstance(exc, urllib.error.HTTPError):
        status = exc.code
        try:
            exc.close()
        except OSError:
            pass
        return status in _TRANSIENT_HTTP_STATUS
    return isinstance(exc, (urllib.error.URLError, TimeoutError, OSError))


class CircuitOpenError(RuntimeError):
    """Raised while a provider circuit is cooling down."""


class ProviderResponseTooLargeError(ValueError):
    """Raised when a provider response exceeds the configured byte limit."""


@dataclass
class _ProviderState:
    lock: threading.RLock = field(default_factory=threading.RLock)
    next_allowed: float = 0.0
    failures: int = 0
    opened_until: float = 0.0
    inflight: dict[str, Future] = field(default_factory=dict)
    cache: dict[str, tuple[float, Any]] = field(default_factory=dict)
    cache_bytes: int = 0


class ProviderCoordinator:
    def __init__(
        self, *, min_interval: float = 1.0, failure_threshold: int = 5,
        cooldown: float = 30.0, dedupe_ttl: float = 2.0,
        max_response_bytes: int = 10 * 1024 * 1024,
        max_cache_bytes: int = 8 * 1024 * 1024,
        max_cache_entries: int = 128,
        clock=time.monotonic, sleeper=time.sleep,
    ):
        if (
            min_interval < 0 or failure_threshold < 1 or cooldown <= 0
            or dedupe_ttl < 0 or max_response_bytes < 1
            or max_cache_bytes < 1 or max_cache_entries < 1
        ):
            raise ValueError("Invalid provider coordinator limits.")
        self.min_interval = min_interval
        self.failure_threshold = failure_threshold
        self.cooldown = cooldown
        self.dedupe_ttl = dedupe_ttl
        self.max_response_bytes = max_response_bytes
        self.max_cache_bytes = max_cache_bytes
        self.max_cache_entries = max_cache_entries
        self.clock = clock
        self.sleeper = sleeper
        self._states: dict[str, _ProviderState] = {}
        self._states_lock = threading.Lock()

    def _state(self, provider: str) -> _ProviderState:
        with self._states_lock:
            return self._states.setdefault(provider, _ProviderState())

    @staticmethod
    def _request_key(request: urllib.request.Request) -> str:
        body = request.data or b""
        # Include a digest of every header so credentials and tenant-specific
        # headers partition cache/in-flight entries without exposing their values.
        headers = b"\0".join(
            name.lower().encode() + b":" + value.encode()
            for name, value in sorted(request.header_items(), key=lambda item: item[0].lower())
        )
        material = b"\0".join((
            request.get_method().encode(),
            request.full_url.encode(),
            hashlib.sha256(body).digest(),
            hashlib.sha256(headers).digest(),
        ))
        return hashlib.sha256(material).hexdigest()

    @staticmethod
    def _remove_cache_entry(state: _ProviderState, key: str) -> None:
        cached = state.cache.pop(key, None)
        if cached is not None:
            state.cache_bytes = max(0, state.cache_bytes - len(cached[1]))

    def _prune_expired_cache(self, state: _ProviderState, now: float) -> None:
        for cache_key, (expires_at, _) in tuple(state.cache.items()):
            if expires_at <= now:
                self._remove_cache_entry(state, cache_key)

    def run(self, provider: str, operation):
        """Run a non-HTTP provider operation under the same per-provider rate/circuit boundary.

        Used by cTrader's isolated TCP worker. The operation is serialized for
        that provider so repeated timeframe requests cannot race its circuit
        state or violate the configured minimum interval.
        """
        if not provider or not callable(operation):
            raise ValueError("Provider name and callable operation are required.")
        state = self._state(provider)
        with state.lock:
            now = self.clock()
            if state.opened_until > now:
                raise CircuitOpenError(f"{provider} circuit is open.")
            delay = max(0.0, state.next_allowed - now)
            state.next_allowed = max(state.next_allowed, now) + self.min_interval
            if delay:
                self.sleeper(delay)
            try:
                result = operation()
            except BaseException as exc:
                if _counts_toward_provider_circuit(exc):
                    state.failures += 1
                    if state.failures >= self.failure_threshold:
                        state.opened_until = self.clock() + self.cooldown
                        state.failures = 0
                raise
            else:
                state.failures = 0
                state.opened_until = 0.0
                return result

    def request_bytes(self, provider: str, request: urllib.request.Request, *, timeout: float) -> bytes:
        if not provider or timeout <= 0:
            raise ValueError("Provider name and positive timeout are required.")
        state = self._state(provider)
        key = self._request_key(request)
        with state.lock:
            # Read time after lock acquisition so waiting cannot revive an expired cache entry.
            now = self.clock()
            if state.opened_until > now:
                raise CircuitOpenError(f"{provider} circuit is open.")
            self._prune_expired_cache(state, now)
            cached = state.cache.get(key)
            if cached:
                return cached[1]
            future = state.inflight.get(key)
            owner = future is None
            if owner:
                future = Future()
                state.inflight[key] = future
        if not owner:
            return future.result()

        try:
            with state.lock:
                delay = max(0.0, state.next_allowed - self.clock())
                state.next_allowed = max(state.next_allowed, self.clock()) + self.min_interval
            if delay:
                self.sleeper(delay)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read(self.max_response_bytes + 1)
            if not isinstance(payload, bytes):
                raise TypeError("Provider response body must be bytes.")
            if len(payload) > self.max_response_bytes:
                raise ProviderResponseTooLargeError(
                    f"{provider} response exceeded the {self.max_response_bytes}-byte limit."
                )
        except BaseException as exc:
            # Always release coalesced waiters, including on process-level
            # interrupts, but only transport failures should trip the circuit.
            with state.lock:
                if _counts_toward_provider_circuit(exc):
                    state.failures += 1
                    if state.failures >= self.failure_threshold:
                        state.opened_until = self.clock() + self.cooldown
                        state.failures = 0
                state.inflight.pop(key, None)
                if not future.done():
                    future.set_exception(exc)
            raise
        else:
            with state.lock:
                state.failures = 0
                state.opened_until = 0.0
                if self.dedupe_ttl and len(payload) <= self.max_cache_bytes:
                    while state.cache and (
                        len(state.cache) >= self.max_cache_entries
                        or state.cache_bytes + len(payload) > self.max_cache_bytes
                    ):
                        self._remove_cache_entry(state, next(iter(state.cache)))
                    state.cache[key] = (self.clock() + self.dedupe_ttl, payload)
                    state.cache_bytes += len(payload)
                state.inflight.pop(key, None)
                future.set_result(payload)
            return payload

    def request_json(self, provider: str, request: urllib.request.Request, *, timeout: float) -> dict:
        payload = self.request_bytes(provider, request, timeout=timeout)
        try:
            result = json.loads(payload.decode("utf-8"))
            if not isinstance(result, dict):
                raise ValueError("Provider response must be a JSON object.")
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            # Preserve the previous contract: malformed JSON is not cached.
            state = self._state(provider)
            with state.lock:
                self._remove_cache_entry(state, self._request_key(request))
            raise
        return result

DEFAULT_PROVIDER_COORDINATOR = ProviderCoordinator()


def request_json(provider: str, request: urllib.request.Request, *, timeout: float) -> dict[str, Any]:
    """Execute a guarded JSON request through the shared process coordinator."""
    if provider == "gemini":
        environment = _PROVIDER_ENVIRONMENT.get()
        if environment is None:
            environment = current_engine_environment("gold")
        SafetyGate.require_ai_provider(environ=environment)
    elif provider == "twelve_data":
        if not _diagnostic_get_allowed(provider, request):
            environment = _PROVIDER_ENVIRONMENT.get()
            if environment is None:
                SafetyGate.require_market_data()
            else:
                SafetyGate.require_market_data(environ=environment)
    else:
        raise ValueError("Unsupported provider.")
    return DEFAULT_PROVIDER_COORDINATOR.request_json(provider, request, timeout=timeout)


def request_bytes(provider: str, request: urllib.request.Request, *, timeout: float) -> bytes:
    """Fetch a non-JSON response through the guarded shared coordinator."""
    if provider not in {"twelve_data", "economic_calendar", "forex_calendar", "market_news", "news_translation", "gold_quote"}:
        raise ValueError("Unsupported external-data provider.")
    if not _diagnostic_get_allowed(provider, request):
        environment = _PROVIDER_ENVIRONMENT.get()
        if environment is None:
            SafetyGate.require_external_access("external_http")
        else:
            SafetyGate.require_external_access("external_http", environ=environment)
    return DEFAULT_PROVIDER_COORDINATOR.request_bytes(provider, request, timeout=timeout)


def request_json_data(provider: str, request: urllib.request.Request, *, timeout: float) -> Any:
    """Fetch and decode any JSON value, including arrays, through the coordinator."""
    if provider not in {"economic_calendar", "forex_calendar", "gold_quote", "news_translation"}:
        raise ValueError("Unsupported external-data provider.")
    payload = request_bytes(provider, request, timeout=timeout)
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        # Invalid JSON must not be replayed from the raw-byte dedupe cache.
        state = DEFAULT_PROVIDER_COORDINATOR._state(provider)
        with state.lock:
            DEFAULT_PROVIDER_COORDINATOR._remove_cache_entry(
                state, DEFAULT_PROVIDER_COORDINATOR._request_key(request)
            )
        raise
