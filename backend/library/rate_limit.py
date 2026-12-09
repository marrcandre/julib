"""Small, injectable per-host pacing and circuit breaking for provider lookups."""

from __future__ import annotations

import copy
import math
import time
from collections.abc import Callable, Mapping

from django.utils.http import parse_http_date_safe


def retry_after_seconds(
    headers: Mapping[str, str], wall_clock: Callable[[], float] = time.time
) -> float | None:
    value = next(
        (value for key, value in headers.items() if key.lower() == "retry-after"),
        None,
    )
    if not isinstance(value, str):
        return None
    value = value.strip(" \t")
    if value.isascii() and value.isdecimal():
        seconds = float(value)
    else:
        timestamp = parse_http_date_safe(value)
        if timestamp is None:
            return None
        seconds = timestamp - wall_clock()
    if not math.isfinite(seconds):
        return None
    return max(0.0, seconds)


class HostRateLimiter:
    """Pace each host independently and suspend only hosts that keep failing."""

    def __init__(
        self,
        min_interval: float = 1.0,
        max_retry_after: float = 60.0,
        fallback_429_cooldown: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        if not math.isfinite(min_interval) or min_interval < 1.0:
            raise ValueError("O intervalo mínimo deve ser de pelo menos 1 segundo.")
        if not math.isfinite(max_retry_after) or max_retry_after < 0:
            raise ValueError("O limite de Retry-After deve ser finito e não negativo.")
        if not math.isfinite(fallback_429_cooldown) or fallback_429_cooldown < min_interval:
            raise ValueError(
                "O cooldown fallback de HTTP 429 deve ser finito e >= intervalo mínimo."
            )
        self.min_interval = min_interval
        self.max_retry_after = max_retry_after
        self.fallback_429_cooldown = fallback_429_cooldown
        self._clock = clock
        self._sleep = sleep
        self._wall_clock = wall_clock
        self._last_request: dict[str, float] = {}
        self._blocked_until: dict[str, float] = {}
        self._rate_limits: dict[str, int] = {}
        self._failures: dict[str, int] = {}
        self._suspended: dict[str, str] = {}
        self._wait_seconds: dict[str, float] = {}
        self._events: list[dict[str, object]] = []

    @property
    def events(self) -> list[dict[str, object]]:
        return copy.deepcopy(self._events)

    @property
    def wait_seconds_by_host(self) -> dict[str, float]:
        return dict(self._wait_seconds)

    @property
    def suspension_reasons(self) -> dict[str, str]:
        return dict(self._suspended)

    def suspension_reason(self, host: str) -> str | None:
        return self._suspended.get(self._normalize_host(host))

    def is_suspended(self, host: str) -> bool:
        return self.suspension_reason(host) is not None

    def before_request(self, host: str, *, max_wait: float = math.inf) -> bool:
        """Wait for a host's pacing/cooldown deadline or suppress if suspended."""
        normalized_host = self._normalize_host(host)
        reason = self._suspended.get(normalized_host)
        if reason:
            self._events.append({"kind": "suppressed", "host": normalized_host, "reason": reason})
            return False

        now = self._clock()
        allowed_at = max(
            self._last_request.get(normalized_host, float("-inf")) + self.min_interval,
            self._blocked_until.get(normalized_host, float("-inf")),
        )
        wait_for = max(0.0, allowed_at - now)
        if wait_for >= max_wait:
            return False
        if wait_for:
            self._sleep(wait_for)
            self._wait_seconds[normalized_host] = (
                self._wait_seconds.get(normalized_host, 0.0) + wait_for
            )
            self._events.append(
                {"kind": "wait", "host": normalized_host, "seconds": round(wait_for, 3)}
            )

        self._last_request[normalized_host] = self._clock()
        return True

    def observe_response(self, host: str, status_code: int, headers: Mapping[str, str]) -> None:
        """Record HTTP health; a first 429 cools down and a second opens the circuit."""
        normalized_host = self._normalize_host(host)
        if status_code == 429:
            count = self._rate_limits.get(normalized_host, 0) + 1
            self._rate_limits[normalized_host] = count
            retry_after = retry_after_seconds(headers, self._wall_clock)
            cooldown = (
                max(self.min_interval, retry_after)
                if retry_after is not None
                else self.fallback_429_cooldown
            )
            reason = None
            if retry_after is not None and retry_after > self.max_retry_after:
                reason = "retry_after_exceeds_limit"
            elif count >= 2:
                reason = "repeated_http_429"
            event: dict[str, object] = {
                "kind": "rate_limited",
                "host": normalized_host,
                "count": count,
                "retry_after_valid": retry_after is not None,
                "retry_after_seconds": retry_after,
                "cooldown_seconds": round(cooldown, 3),
            }
            if reason:
                self._suspended[normalized_host] = reason
                event["suspension_reason"] = reason
            else:
                self._blocked_until[normalized_host] = max(
                    self._blocked_until.get(normalized_host, 0.0), self._clock() + cooldown
                )
            self._events.append(event)
            return

        if 200 <= status_code < 400 or status_code == 404:
            self._failures[normalized_host] = 0
            return
        if status_code >= 400:
            self.observe_failure(normalized_host, status_code=status_code)

    def observe_failure(self, host: str, status_code: int | None = None) -> None:
        """Count transport/HTTP failures and open this host after three consecutive ones."""
        normalized_host = self._normalize_host(host)
        count = self._failures.get(normalized_host, 0) + 1
        self._failures[normalized_host] = count
        event: dict[str, object] = {
            "kind": "failure",
            "host": normalized_host,
            "count": count,
            "status_code": status_code,
        }
        if count >= 3:
            reason = "repeated_provider_failures"
            self._suspended[normalized_host] = reason
            event["suspension_reason"] = reason
        self._events.append(event)

    @staticmethod
    def _normalize_host(host: str) -> str:
        normalized = host.strip().rstrip(".").lower()
        if not normalized:
            raise ValueError("O host da requisição não pode ser vazio.")
        return normalized
