"""Book discovery and bounded, exact-edition enrichment without book mutations."""

import copy
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit
from uuid import UUID, uuid4

import httpx
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError

from .book_http import bounded_get
from .enrichment_controls import ControlLimited, ControlUnavailable, EnrichmentControls
from .metadata import (
    DESCRIPTION_MAX_LENGTH,
    SUBTITLE_MAX_LENGTH,
    normalize_subjects,
)
from .rate_limit import HostRateLimiter, retry_after_seconds
from .services import ISBN_SEPARATORS, normalize_isbn, optional_page_count, trim_isbn_whitespace

HEADERS = {"User-Agent": "Julib/0.1 (personal-library; marcoandre@gmail.com)"}
FIELDS = ("title", "authors", "publisher", "year", "language", "page_count", "edition")
METADATA_FIELDS = (*FIELDS, "subtitle", "description", "subjects")
PROVIDER_PRIORITY_PROFILES = {
    "brazilian": ("cbl", "openlibrary", "mercado-editorial", "google"),
    "international": ("openlibrary", "google", "cbl", "mercado-editorial"),
    "unknown": ("openlibrary", "google", "cbl", "mercado-editorial"),
}
PROVIDER_NAMES = tuple(
    dict.fromkeys(
        provider for profile in PROVIDER_PRIORITY_PROFILES.values() for provider in profile
    )
)
# Compatibility alias for callers that need the pre-classification fallback order.
PROVIDER_PRIORITIES = PROVIDER_PRIORITY_PROFILES["unknown"]
PROVIDER_API_HOSTS = {
    "openlibrary": "openlibrary.org",
    "google": "www.googleapis.com",
    "cbl": "brasilapi.com.br",
    "mercado-editorial": "brasilapi.com.br",
}
FIELD_LIMITS = {"subtitle": SUBTITLE_MAX_LENGTH, "description": DESCRIPTION_MAX_LENGTH}
IMAGE_HOSTS = {
    "books.google.com",
    "books.googleusercontent.com",
    "covers.openlibrary.org",
    "res.cloudinary.com",
    "storage.googleapis.com",
    "api.mercadoeditorial.org",
    "images.mercadoeditorial.org",
    "cdn.mercadoeditorial.org",
    "images-na.ssl-images-amazon.com",
    "images-eu.ssl-images-amazon.com",
}
ENRICHMENT_IMAGE_HOSTS = IMAGE_HOSTS - {"res.cloudinary.com"}
MAX_ENRICHMENT_IMAGE_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class ValidatedImage:
    url: str
    content_type: str
    sha256: str
    size: int


def is_google_books_host(host: str) -> bool:
    return host.lower().rstrip(".") in {
        PROVIDER_API_HOSTS["google"],
        "books.google.com",
        "books.googleusercontent.com",
        "storage.googleapis.com",
    }


def archive_image_host(host: str) -> bool:
    return host == "archive.org" or bool(re.fullmatch(r"ia[0-9]+\.(?:us|eu)\.archive\.org", host))


def all_provider_hosts_suspended(limiter: HostRateLimiter, *, sandbox_mode: bool = False) -> bool:
    """Consider only bibliographic hosts enabled for this run."""
    return all(
        limiter.is_suspended(host)
        for host in set(PROVIDER_API_HOSTS.values())
        if not (sandbox_mode and is_google_books_host(host))
    )


def normalized_identifier(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    try:
        return normalize_isbn(value)
    except ValidationError:
        return ""


def classify_isbn(isbn: Any) -> str:
    """Classify ISBN registration origin using the official Brazilian group ranges.

    The International ISBN Agency assigns Brazil groups 978-65 and 978-85.
    A checksum-valid ISBN outside those groups uses the international profile;
    invalid or absent identifiers retain the previous fallback order.
    """
    normalized = normalized_identifier(isbn)
    if not normalized:
        return "unknown"
    if normalized.startswith(("97865", "97885")):
        return "brazilian"
    return "international"


def provider_priority_for_isbn(isbn: Any) -> tuple[str, ...]:
    return PROVIDER_PRIORITY_PROFILES[classify_isbn(isbn)]


def provider_priority_policy() -> dict[str, list[str]]:
    return {key: list(value) for key, value in PROVIDER_PRIORITY_PROFILES.items()}


class _DescriptionText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip_depth += 1
        elif not self._skip_depth and tag in {"p", "div", "br", "li"}:
            self.parts.append("\n\n" if tag in {"p", "div", "li"} else "\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip_depth:
            self._skip_depth -= 1
        elif not self._skip_depth and tag in {"p", "div", "li"}:
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def bounded_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    return value if len(value) <= limit else ""


def plain_description(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("value")
    if not isinstance(value, str) or not value.strip():
        return ""
    parser = _DescriptionText()
    try:
        parser.feed(value)
        parser.close()
    except ValueError:
        return ""
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return bounded_text(text, FIELD_LIMITS["description"])


class Lookup:
    def __init__(
        self,
        rate_limiter: HostRateLimiter | None = None,
        *,
        sandbox_mode: bool = False,
        controls: EnrichmentControls | None = None,
        nonce: UUID | None = None,
        paced: bool = False,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._clock = clock or time.monotonic
        self._sleep = sleep
        self._wall_clock = wall_clock
        self.deadline = self._clock() + 18
        self.controls = controls
        self.nonce = nonce or uuid4()
        self.paced = paced
        self._sequence = 0
        self.control_unavailable = False
        self.rate_limiter = rate_limiter
        self.sandbox_mode = sandbox_mode or settings.SANDBOX_MODE
        self.failures = 0
        self.providers_queried: list[str] = []
        self.provider_failures: dict[str, int] = {}
        self.provider_outcomes: dict[str, str] = {}
        self.isbn_mismatches: set[str] = set()
        self._host_metrics: dict[tuple[str, str], dict[str, int | float]] = {}
        self.request_events: list[dict[str, Any]] = []
        self.request_sequence: list[str] = []
        self.provider_attempts: list[dict[str, Any]] = []
        self.field_provider_results: dict[str, list[dict[str, Any]]] = {}
        self.provider_call_sequence: list[str] = []
        self.google_books_api_key_used = False
        self.effective_priority: tuple[str, ...] = ()
        self.isbn_classification = "unknown"

    @classmethod
    def shared(cls, **options):
        """Use the current database's reservations on every application entry point."""
        return cls(controls=EnrichmentControls(), **options)

    def _provider(self, url: str, params: dict[str, Any]) -> str:
        host = (urlsplit(url).hostname or "").lower()
        if host.endswith(("googleapis.com", "google.com", "googleusercontent.com")):
            name = "google"
        elif host.endswith("brasilapi.com.br"):
            name = str(params.get("providers") or "")
        elif host.endswith("openlibrary.org"):
            name = "openlibrary"
        elif host.endswith("mercadoeditorial.org"):
            name = "mercado-editorial"
        elif host == "res.cloudinary.com":
            name = "cloudinary"
        else:
            name = ""
        if name and name not in self.providers_queried:
            self.providers_queried.append(name)
        return name

    @property
    def usage_summary(self) -> list[dict[str, Any]]:
        fields = ("http_requests", "http_429", "suppressed_requests", "wait_seconds")
        return [
            {"provider": provider, "host": host, **{key: metric[key] for key in fields}}
            for (provider, host), metric in self._host_metrics.items()
        ]

    @property
    def request_metrics(self) -> dict[str, dict[str, int | float]]:
        totals: dict[str, dict[str, int | float]] = {}
        for (provider, _), metric in self._host_metrics.items():
            total = totals.setdefault(provider, {})
            for key, value in metric.items():
                total[key] = total.get(key, 0) + value
        return totals

    def _metric(self, provider: str, host: str) -> dict[str, int | float]:
        return self._host_metrics.setdefault(
            (provider, host),
            {
                "http_requests": 0,
                "successful_responses": 0,
                "not_found_responses": 0,
                "http_429": 0,
                "technical_failures": 0,
                "deadline_exhaustions": 0,
                "suppressed_requests": 0,
                "wait_seconds": 0.0,
            },
        )

    def _suppress(self, host: str, provider: str, reason: str, retry_after: int | None = None):
        self._metric(provider, host)["suppressed_requests"] += 1
        self.request_events.append(
            {
                "provider": provider,
                "host": host,
                "outcome": "suppressed",
                "reason": reason,
                "retry_after_seconds": retry_after,
            }
        )

    def _sandbox_blocked(self, host: str, provider: str) -> bool:
        if not self.sandbox_mode:
            return False
        if is_google_books_host(host):
            self._suppress(host, provider, "sandbox_google_disabled")
            return True
        if host == "res.cloudinary.com":
            self._suppress(host, provider, "sandbox_cloudinary_disabled")
            return True
        return False

    def _reserve(self, host: str, provider: str) -> bool:
        assert self.controls is not None
        budget = getattr(settings, "ENRICHMENT_HTTP_DAILY_BUDGETS", {}).get(host)
        while not self.control_unavailable:
            try:
                if self.controls.reserve_http(
                    self.nonce,
                    self._sequence,
                    host,
                    paced=self.paced,
                    daily_budget=budget,
                    remaining=lambda: self.deadline - self._clock(),
                ):
                    return True
                self._suppress(host, provider, "duplicate_request")
                return False
            except ControlLimited as limit:
                if limit.reason != "pacing" or limit.retry_after >= self.deadline - self._clock():
                    self._suppress(host, provider, limit.reason, limit.retry_after)
                    return False
                self._sleep(limit.retry_after)
                self._metric(provider, host)["wait_seconds"] += limit.retry_after
                if self._clock() >= self.deadline:
                    self._suppress(host, provider, "deadline")
                    return False
            except ControlUnavailable:
                self.control_unavailable = True
        self.failures += 1
        self._suppress(host, provider, "enrichment_controls_unavailable")
        return False

    def _observe(
        self, host: str, response: httpx.Response | None, retry_after: float | None = None
    ) -> None:
        if self.rate_limiter:
            if response is None:
                self.rate_limiter.observe_failure(host)
            else:
                self.rate_limiter.observe_response(host, response.status_code, response.headers)
        if self.controls:
            try:
                self.controls.record_response(
                    self.nonce,
                    self._sequence,
                    host,
                    response.status_code if response is not None else None,
                    retry_after=retry_after,
                    remaining=lambda: self.deadline - self._clock(),
                )
            except (ControlLimited, ControlUnavailable):
                # Dispatch already happened. Keep the debit and its expiring lease.
                self.control_unavailable = True

    def _request(
        self,
        url: str,
        *,
        params: dict[str, Any] | None,
        timeout: float,
        max_bytes: int,
    ) -> httpx.Response | None:
        host = urlsplit(url).hostname or ""
        provider = self._provider(url, params or {}) or "other"
        metric = self._metric(provider, host)
        if self._sandbox_blocked(host, provider):
            return None
        if self.rate_limiter:
            before_wait = self.rate_limiter.wait_seconds_by_host.get(host, 0.0)
            if not self.rate_limiter.before_request(host, max_wait=self.deadline - self._clock()):
                self._suppress(
                    host, provider, self.rate_limiter.suspension_reason(host) or "deadline"
                )
                return None
            metric["wait_seconds"] += (
                self.rate_limiter.wait_seconds_by_host.get(host, 0.0) - before_wait
            )
        self._sequence += 1
        if self.controls and not self._reserve(host, provider):
            return None
        remaining = self.deadline - self._clock()
        if remaining <= 0:
            self._suppress(host, provider, "deadline")
            return None
        if params is not None and host == PROVIDER_API_HOSTS["google"]:
            if key := os.environ.get("GOOGLE_BOOKS_API_KEY"):
                params = {**params, "key": key}
                self.google_books_api_key_used = True
        metric["http_requests"] += 1
        self.request_sequence.append(provider)
        request_started = self._clock()
        try:
            response = bounded_get(
                url,
                params=params,
                headers=HEADERS,
                timeout=min(timeout, remaining),
                deadline=self.deadline,
                max_bytes=max_bytes,
            )
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
            metric["technical_failures"] += 1
            self.provider_failures[provider] = self.provider_failures.get(provider, 0) + 1
            cause: BaseException = exc
            while cause.__cause__ is not None:
                cause = cause.__cause__
            self.request_events.append(
                {
                    "provider": provider,
                    "host": host,
                    "endpoint": urlsplit(url).path,
                    "outcome": "transport_failure",
                    "elapsed_seconds": round(self._clock() - request_started, 3),
                    "diagnostic": {
                        "exception_type": type(exc).__name__,
                        "cause_type": type(cause).__name__,
                        "errno": getattr(cause, "errno", None),
                    },
                }
            )
            self._observe(host, None)
            raise
        outcome = "successful" if 200 <= response.status_code < 300 else "http_error"
        if response.status_code == 404:
            metric["not_found_responses"] += 1
            outcome = "not_found"
        elif response.status_code == 429:
            metric["http_429"] += 1
            outcome = "http_429"
        elif response.status_code >= 400:
            metric["technical_failures"] += 1
            self.provider_failures[provider] = self.provider_failures.get(provider, 0) + 1
        elif 200 <= response.status_code < 300:
            metric["successful_responses"] += 1
        event: dict[str, Any] = {
            "provider": provider,
            "host": host,
            "endpoint": urlsplit(url).path,
            "status_code": response.status_code,
            "outcome": outcome,
            "elapsed_seconds": round(self._clock() - request_started, 3),
        }
        self.request_events.append(event)
        retry_after = None
        if response.status_code == 429:
            retry_after = retry_after_seconds(response.headers, self._wall_clock)
            event["retry_after_seconds"] = retry_after
        # Successful JSON is recorded after validating its shape. Images and
        # redirects have no JSON validation step.
        if params is None or not 200 <= response.status_code < 300:
            self._observe(host, response, retry_after)
        if response.status_code >= 400 and response.status_code != 404:
            event["diagnostic"] = self._http_error_diagnostic(response)
        return response

    @staticmethod
    def _http_error_diagnostic(response: httpx.Response) -> dict[str, Any]:
        """Keep only bounded, allowlisted provider error details; never store headers."""
        try:
            payload = response.json()
        except (ValueError, TypeError):
            return {"body_format": "non_json_or_invalid"}
        error = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(error, dict):
            return {"body_format": "json_without_error_object"}

        def safe_text(value: str, limit: int = 100) -> str:
            value = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED_API_KEY]", value)
            value = re.sub(
                r"(?i)(key|token|secret|authorization)([=: ]+)\S+",
                r"\1\2[REDACTED]",
                value,
            )
            return value[:limit]

        reasons = []
        items = error.get("errors")
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                reasons.append(safe_text(item["reason"]))
        message = error.get("message")
        if isinstance(message, str):
            message = safe_text(message, limit=500)
        else:
            message = ""
        status = error.get("status")
        return {
            "code": error.get("code") if isinstance(error.get("code"), int) else None,
            "status": safe_text(status) if isinstance(status, str) else "",
            "reason": reasons[0] if reasons else "",
            "reasons": reasons[:8],
            "message": message,
        }

    def json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        provider = self._provider(url, params)
        host = urlsplit(url).hostname or ""
        if self._sandbox_blocked(host, provider):
            return {}
        key = (
            "books:v2:"
            + hashlib.sha256(json.dumps([url, params], sort_keys=True).encode()).hexdigest()
        )
        saved = cache.get(key)
        if isinstance(saved, dict):
            return copy.deepcopy(saved)
        remaining = self.deadline - self._clock()
        if remaining <= 0:
            self.failures += 1
            self._metric(provider or "other", host)["deadline_exhaustions"] += 1
            if provider:
                self.provider_failures[provider] = self.provider_failures.get(provider, 0) + 1
            self.request_events.append(
                {
                    "provider": provider or "other",
                    "host": urlsplit(url).hostname or "",
                    "endpoint": urlsplit(url).path,
                    "outcome": "deadline_exceeded",
                    "diagnostic": {"reason": "per_book_deadline_exhausted"},
                }
            )
            return {}
        try:
            response = self._request(
                url,
                params=params,
                timeout=min(4, remaining),
                max_bytes=1024 * 1024,
            )
            if response is None:
                return {}
            if response.status_code == 429:
                self.failures += 1
                return {}
            if response.status_code == 404:
                return {}
            response.raise_for_status()
            value = response.json()
            if not isinstance(value, dict):
                raise ValueError("Provider response must be a JSON object")
            self._observe(host, response)
            if (
                value.get("items")
                or value.get("docs")
                or value.get("title")
                or any(k.startswith("ISBN:") for k in value)
            ):
                cache.set(key, value, 300)
            return value
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            self.failures += 1
            # _request already counted transport/HTTP failures; decoding failures need
            # a separate technical event because the HTTP response itself succeeded.
            last_event = self.request_events[-1] if self.request_events else {}
            if (
                provider
                and last_event.get("provider") == provider
                and last_event.get("outcome") == "successful"
            ):
                last_event["outcome"] = "invalid_response"
                last_event["diagnostic"] = {"reason": "invalid_json_or_response_shape"}
                self.provider_failures[provider] = self.provider_failures.get(provider, 0) + 1
                metric = self._metric(provider, host)
                metric["successful_responses"] = max(0, metric["successful_responses"] - 1)
                metric["technical_failures"] += 1
                self._observe(host, None)
            return {}

    def image(self, value: Any) -> str:
        url = safe_image_url(value)
        if not url:
            return ""
        host = urlsplit(url).hostname or ""
        if self.sandbox_mode and self._sandbox_blocked(host, self._provider(url, {}) or "other"):
            return ""
        key = "book-image:v3:" + hashlib.sha256(url.encode()).hexdigest()
        saved = cache.get(key)
        if isinstance(saved, str) and safe_image_url(saved):
            if self.sandbox_mode and self._sandbox_blocked(
                urlsplit(saved).hostname or "", self._provider(saved, {}) or "other"
            ):
                return ""
            return saved
        for _ in range(3):
            remaining = self.deadline - self._clock()
            if remaining <= 0:
                host = urlsplit(url).hostname or ""
                provider = self._provider(url, {}) or "other"
                self._metric(provider, host)["deadline_exhaustions"] += 1
                self.request_events.append(
                    {
                        "provider": provider,
                        "host": host,
                        "endpoint": urlsplit(url).path,
                        "outcome": "deadline_exceeded",
                        "diagnostic": {"reason": "per_book_deadline_exhausted"},
                    }
                )
                return ""
            try:
                response = self._request(
                    url,
                    params=None,
                    timeout=min(4, remaining),
                    max_bytes=5 * 1024 * 1024,
                )
                if response is None or response.status_code == 429:
                    return ""
                if response.status_code in {301, 302, 303, 307, 308}:
                    url = safe_image_url(urljoin(url, response.headers.get("location", "")))
                    if not url:
                        return ""
                    continue
                if (
                    response.status_code == 200
                    and response.headers.get("content-type", "").lower().startswith("image/")
                    and 64 <= len(response.content) <= 5 * 1024 * 1024
                ):
                    cache.set(key, url, 300)
                    return url
            except (httpx.HTTPError, ValueError):
                return ""
            return ""
        return ""

    def image_candidate(self, url: str, *, bypass_cache: bool = True) -> ValidatedImage | None:
        """Fetch and validate image bytes without using the legacy URL cache.

        `bypass_cache` remains explicit at the call site; this method always fetches
        fresh bytes because preview/apply must sign and revalidate the same content.
        """
        del bypass_cache
        current = safe_enrichment_image_url(url)
        if not current:
            return None
        for redirect_count in range(4):
            remaining = self.deadline - self._clock()
            if remaining <= 0:
                host = urlsplit(current).hostname or ""
                provider = self._provider(current, {}) or "other"
                self._metric(provider, host)["deadline_exhaustions"] += 1
                self.request_events.append(
                    {
                        "provider": provider,
                        "host": host,
                        "endpoint": urlsplit(current).path,
                        "outcome": "deadline_exceeded",
                        "diagnostic": {"reason": "per_book_deadline_exhausted"},
                    }
                )
                return None
            try:
                response = self._request(
                    current,
                    params=None,
                    timeout=min(4, remaining),
                    max_bytes=MAX_ENRICHMENT_IMAGE_BYTES,
                )
            except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                return None
            if response is None or self._clock() >= self.deadline:
                return None
            if response.status_code in {301, 302, 303, 307, 308}:
                if redirect_count == 3:
                    return None
                location = response.headers.get("location", "")
                current = safe_enrichment_image_url(urljoin(current, location))
                if not current:
                    return None
                continue
            if response.status_code != 200:
                return None
            content = response.content
            if not content or len(content) > MAX_ENRICHMENT_IMAGE_BYTES:
                return None
            if response.headers.get("content-encoding", "identity").lower() not in {
                "",
                "identity",
            }:
                return None
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            signatures = {
                "image/jpeg": content.startswith(b"\xff\xd8\xff"),
                "image/png": content.startswith(b"\x89PNG\r\n\x1a\n"),
                "image/webp": content.startswith(b"RIFF")
                and len(content) >= 12
                and content[8:12] == b"WEBP",
            }
            if len(content) < 64 or not signatures.get(content_type, False):
                return None
            return ValidatedImage(
                url=current,
                content_type=content_type,
                sha256=hashlib.sha256(content).hexdigest(),
                size=len(content),
            )
        return None


def safe_image_url(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return ""
    url = value.replace("http:", "https:", 1)
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not (
                parsed.hostname in IMAGE_HOSTS
                or (
                    (parsed.hostname == "archive.org" and parsed.path.startswith("/download/"))
                    or (
                        parsed.hostname != "archive.org"
                        and archive_image_host(parsed.hostname or "")
                        and (
                            parsed.path.startswith("/download/")
                            or parsed.path == "/view_archive.php"
                        )
                    )
                )
            )
            or parsed.port not in {None, 443}
            or parsed.username
            or parsed.password
        ):
            return ""
    except ValueError:
        return ""
    return (
        str(httpx.URL(url).copy_set_param("default", "false"))
        if parsed.hostname == "covers.openlibrary.org"
        else url
    )


def safe_enrichment_image_url(value: Any) -> str:
    """Strict HTTPS allowlist for the new enrichment fetch; never admit Cloudinary."""
    if not isinstance(value, str) or not value or len(value) > 1000:
        return ""
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or host == "res.cloudinary.com"
            or not (
                host in ENRICHMENT_IMAGE_HOSTS
                or (host == "archive.org" and parsed.path.startswith("/download/"))
                or (
                    archive_image_host(host)
                    and (parsed.path.startswith("/download/") or parsed.path == "/view_archive.php")
                )
            )
            or port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            return ""
    except ValueError:
        return ""
    credential_names = {
        "key",
        "api_key",
        "apikey",
        "token",
        "access_token",
        "secret",
        "client_secret",
        "password",
        "auth",
        "authorization",
        "credential",
        "signature",
        "sig",
        "x-amz-credential",
        "x-amz-signature",
        "x-amz-security-token",
        "awsaccesskeyid",
        "x-goog-signature",
    }
    if any(
        key.lower() in credential_names
        for key, _ in parse_qsl(parsed.query, keep_blank_values=True)
    ):
        return ""
    try:
        normalized = str(httpx.URL(value))
    except (httpx.InvalidURL, ValueError):
        return ""
    return normalized


def objects(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def strings(value: Any) -> list[str]:
    return (
        [v.strip() for v in value if isinstance(v, str) and v.strip()]
        if isinstance(value, list)
        else []
    )


def edition_data(data: dict[str, Any]) -> dict[str, Any]:
    """Read a single edition, never aggregate work-level bibliographic fields."""
    identifiers = [
        normalized_identifier(value)
        for value in strings(data.get("isbn_13")) + strings(data.get("isbn_10"))
    ]
    languages = []
    codes = {
        "por": "pt",
        "eng": "en",
        "spa": "es",
        "fre": "fr",
        "fra": "fr",
        "ger": "de",
        "deu": "de",
        "ita": "it",
        "jpn": "ja",
    }
    for item in objects(data.get("languages")):
        key = item.get("key")
        if isinstance(key, str) and re.fullmatch(r"/languages/[a-z]{3}", key):
            code = key.rsplit("/", 1)[-1]
            languages.append(codes.get(code, code))
    date = re.search(r"\b\d{4}\b", str(data.get("publish_date") or ""))
    covers = data.get("covers")
    cover_id = (
        next((c for c in covers if type(c) is int and c > 0), None)
        if isinstance(covers, list)
        else None
    )
    return candidate(
        {
            "title": data.get("title") if isinstance(data.get("title"), str) else "",
            "authors": ["Autoria desconhecida"],
            "isbn": next((value for value in identifiers if value), ""),
            "publisher": "; ".join(strings(data.get("publishers"))),
            "year": date.group() if date else "",
            "page_count": optional_page_count(data.get("number_of_pages")),
            "language": "; ".join(dict.fromkeys(languages)),
            "edition": data.get("edition_name")
            if isinstance(data.get("edition_name"), str)
            else "",
            "subtitle": bounded_text(data.get("subtitle"), FIELD_LIMITS["subtitle"]),
            "description": plain_description(data.get("description")),
            "subjects": normalize_subjects(data.get("subjects")),
            "cover_url": f"https://covers.openlibrary.org/b/id/{cover_id}-M.jpg?default=false"
            if cover_id
            else "",
        },
        "openlibrary",
        str(data.get("key") or ""),
        provenance_details={
            "description": {"record_type": "edition"},
        },
    )


def candidate(
    data: dict[str, Any],
    source: str,
    identifier: str,
    origin: str | None = None,
    provenance_details: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    data = {**data, "source": source, "source_id": identifier}
    data["provenance"] = {
        field: {
            "source": origin or source,
            "source_id": identifier,
            **({"url": data[field]} if field == "cover_url" else {}),
            **(provenance_details or {}).get(field, {}),
        }
        for field in (*METADATA_FIELDS, "cover_url")
        if data.get(field)
    }
    return data


def _provider_for(candidate_data: dict[str, Any], field: str) -> str:
    provenance = candidate_data.get("provenance")
    origin = provenance.get(field) if isinstance(provenance, dict) else None
    if isinstance(origin, dict) and isinstance(origin.get("source"), str):
        return origin["source"]
    source = candidate_data.get("source")
    return source if isinstance(source, str) else ""


def _provider_value(field: str, value: Any) -> Any:
    if field == "subtitle":
        return bounded_text(value, FIELD_LIMITS["subtitle"])
    if field == "description":
        return plain_description(value)
    if field == "subjects":
        return normalize_subjects(value)
    if field == "authors":
        if value == ["Autoria desconhecida"]:
            return []
        if not isinstance(value, list):
            return []
        return [name.strip() for name in value if isinstance(name, str) and name.strip()]
    if field == "page_count":
        return optional_page_count(value)
    if isinstance(value, str):
        return value.strip()
    return value


def resolve_candidates(
    candidates: list[dict[str, Any]], isbn: str, fields: set[str]
) -> dict[str, tuple[Any, dict[str, Any]]]:
    """Choose the highest-priority usable candidate independently for each field."""
    if not normalized_identifier(isbn):
        return {}
    resolved: dict[str, tuple[Any, dict[str, Any]]] = {}
    for field in fields:
        priorities = provider_priority_for_isbn(isbn)
        for provider in priorities:
            for item in candidates:
                if _provider_for(item, field) != provider:
                    continue
                value = _provider_value(field, item.get(field))
                if value in (None, "", []):
                    continue
                provenance = item.get("provenance", {})
                origin = provenance.get(field) if isinstance(provenance, dict) else None
                if isinstance(origin, dict):
                    resolved[field] = (value, copy.deepcopy(origin))
                else:
                    resolved[field] = (
                        value,
                        {"source": provider, "source_id": str(item.get("source_id", ""))},
                    )
                break
            if field in resolved:
                break
    return resolved


def google(lookup: Lookup, query: str, isbn: str) -> list[dict[str, Any]]:
    response = lookup.json(
        "https://www.googleapis.com/books/v1/volumes", {"q": query, "maxResults": 12}
    )
    results = []
    for item in objects(response.get("items")):
        if not isinstance(item, dict) or not isinstance(item.get("volumeInfo"), dict):
            continue
        info = item["volumeInfo"]
        identifiers = {
            normalized_identifier(i.get("identifier"))
            for i in objects(info.get("industryIdentifiers"))
            if isinstance(i, dict)
        } - {""}
        if isbn and isbn not in identifiers:
            if identifiers and hasattr(lookup, "isbn_mismatches"):
                lookup.isbn_mismatches.add("google")
            continue
        if not info.get("title") or not item.get("id"):
            continue
        images = info.get("imageLinks") or {}
        if not isinstance(images, dict):
            images = {}
        cover = next(
            (
                images[k]
                for k in ("large", "medium", "small", "thumbnail", "smallThumbnail")
                if isinstance(images.get(k), str)
            ),
            "",
        )
        results.append(
            candidate(
                {
                    "title": info["title"],
                    "subtitle": bounded_text(info.get("subtitle"), FIELD_LIMITS["subtitle"]),
                    "authors": strings(info.get("authors")) or ["Autoria desconhecida"],
                    "isbn": isbn or next(iter(sorted(identifiers)), ""),
                    "publisher": info.get("publisher") or "",
                    "year": str(info.get("publishedDate") or "")[:4],
                    "language": info.get("language") or "",
                    "page_count": optional_page_count(info.get("pageCount")),
                    "description": plain_description(info.get("description")),
                    "subjects": normalize_subjects(info.get("categories")),
                    "cover_url": cover.replace("http:", "https:", 1),
                },
                "google",
                str(item["id"]),
            )
        )
    return results


def brazil(lookup: Lookup, isbn: str, provider: str) -> dict[str, Any]:
    data = lookup.json("https://brasilapi.com.br/api/isbn/v1/" + isbn, {"providers": provider})
    returned_isbn = normalized_identifier(data.get("isbn"))
    if returned_isbn and returned_isbn != isbn and hasattr(lookup, "isbn_mismatches"):
        lookup.isbn_mismatches.add(provider)
    if returned_isbn != isbn or not data.get("title"):
        return {}
    return candidate(
        {
            "title": data["title"],
            "subtitle": bounded_text(data.get("subtitle"), FIELD_LIMITS["subtitle"]),
            "authors": strings(data.get("authors")) or ["Autoria desconhecida"],
            "isbn": isbn,
            "publisher": data.get("publisher") or "",
            "year": str(data.get("year") or ""),
            "page_count": optional_page_count(data.get("page_count")),
            "description": plain_description(data.get("synopsis") or data.get("description")),
            "subjects": normalize_subjects(data.get("subjects")),
            "cover_url": data.get("cover_url") or "",
        },
        "brasilapi",
        isbn,
        data.get("provider") if data.get("provider") in {"cbl", "mercado-editorial"} else provider,
    )


def openlibrary(lookup: Lookup, isbn: str) -> dict[str, Any]:
    response = lookup.json(
        "https://openlibrary.org/api/books",
        {"bibkeys": f"ISBN:{isbn}", "format": "json", "jscmd": "data"},
    )
    data = response.get(f"ISBN:{isbn}")
    if not isinstance(data, dict):
        data = {}
    detail_response = lookup.json(
        "https://openlibrary.org/api/books",
        {"bibkeys": f"ISBN:{isbn}", "format": "json", "jscmd": "details"},
    )
    entry = detail_response.get(f"ISBN:{isbn}")
    detail = entry.get("details", {}) if isinstance(entry, dict) else {}
    if not isinstance(detail, dict):
        detail = {}
    identifiers = {
        normalized_identifier(value)
        for value in strings(detail.get("isbn_13")) + strings(detail.get("isbn_10"))
    }
    extra = edition_data(detail) if isbn in identifiers else {}
    if not data.get("title"):
        return extra if extra.get("title") else {}
    cover = data.get("cover") or {}
    publishers = objects(data.get("publishers"))
    date = re.search(r"\b\d{4}\b", str(data.get("publish_date") or ""))
    result = candidate(
        {
            "title": data["title"],
            "authors": [
                x["name"]
                for x in objects(data.get("authors"))
                if isinstance(x, dict) and isinstance(x.get("name"), str)
            ]
            or ["Autoria desconhecida"],
            "isbn": isbn,
            "publisher": next(
                (
                    x["name"]
                    for x in publishers
                    if isinstance(x, dict) and isinstance(x.get("name"), str)
                ),
                "",
            ),
            "year": date.group() if date else "",
            "page_count": optional_page_count(data.get("number_of_pages")),
            "cover_url": (cover.get("large") or cover.get("medium") or cover.get("small") or "")
            if isinstance(cover, dict)
            else "",
        },
        "openlibrary",
        str(data.get("key") or f"ISBN:{isbn}"),
    )

    for field in (*METADATA_FIELDS, "cover_url"):
        if not result.get(field) and extra.get(field):
            result[field] = extra[field]
            result["provenance"][field] = extra["provenance"][field]
    if not result.get("description") and isbn in identifiers:
        for work in objects(detail.get("works")):
            key = work.get("key")
            if not isinstance(key, str) or not re.fullmatch(r"/works/OL[0-9]+W", key):
                continue
            work_data = lookup.json("https://openlibrary.org" + key + ".json", {})
            description = plain_description(work_data.get("description"))
            if description:
                result["description"] = description
                result["provenance"]["description"] = {
                    "source": "openlibrary",
                    "source_id": key,
                    "record_type": "work",
                }
                break
    if not result.get("cover_url") and extra.get("cover_url"):
        result["cover_url"] = extra["cover_url"]
        result["provenance"]["cover_url"] = extra["provenance"]["cover_url"]
    return result


def missing(value: Any) -> bool:
    return not value or value == ["Autoria desconhecida"]


def complete(data: dict[str, Any]) -> bool:
    return all(
        not missing(data.get(field))
        for field in (
            *METADATA_FIELDS,
            "cover_url",
        )
    )


def fill(result: dict[str, Any], extra: dict[str, Any], lookup: Lookup) -> None:
    origins = result.setdefault("provenance", {})
    for field in FIELDS:
        if missing(result.get(field)) and not missing(extra.get(field)):
            result[field] = extra[field]
            origins[field] = extra.get("provenance", {}).get(field, {})
        elif (
            not missing(result.get(field))
            and not missing(extra.get(field))
            and result[field] != extra[field]
        ):
            origin = origins.setdefault(
                field,
                {
                    "source": result.get("source", "manual"),
                    "source_id": result.get("source_id", ""),
                },
            )
            source = (
                extra.get("provenance", {}).get(field, {}).get("source", extra.get("source", ""))
            )
            value = "; ".join(extra[field]) if isinstance(extra[field], list) else str(extra[field])
            alternative = f"{source}: {value[:300]}"
            alternatives = origin.setdefault("alternatives", [])
            if alternative not in alternatives and len(alternatives) < 4:
                alternatives.append(alternative)
    if not result.get("cover_url") and extra.get("cover_url"):
        image = lookup.image(extra["cover_url"])
        if image:
            result["cover_url"] = image
            origins["cover_url"] = {
                **extra.get("provenance", {}).get("cover_url", {}),
                "url": image,
            }


def enrich_book(
    base: dict[str, Any],
    lookup: Lookup | None = None,
    *,
    requested_fields: Sequence[str] | None = None,
    validate_cover: bool = True,
) -> dict[str, Any]:
    """Only server-fetched API images are probed, never URLs from the caller.

    New enrichment previews set `validate_cover=False` to pass a provider URL to
    the stricter uncached byte validator in `EnrichmentService`.
    """
    lookup = lookup or Lookup()
    result = copy.deepcopy(base)
    isbn = normalized_identifier(result.get("isbn"))
    if not isbn:
        return result
    result["isbn"] = isbn
    classification = classify_isbn(isbn)
    priority = provider_priority_for_isbn(isbn)
    lookup.isbn_classification = classification
    lookup.effective_priority = priority
    origins = result.setdefault("provenance", {})
    own_cover = result.get("cover_url") and (
        origins.get("cover_url", {}).get("source") == "manual"
        or result.get("cover_id")
        or (
            urlsplit(result["cover_url"]).hostname == "res.cloudinary.com"
            and not origins.get("cover_url")
        )
    )
    if not own_cover:
        result["cover_url"] = ""
        origins.pop("cover_url", None)
    sources = {
        "cbl": lambda: brazil(lookup, isbn, "cbl"),
        "mercado-editorial": lambda: brazil(lookup, isbn, "mercado-editorial"),
        "openlibrary": lambda: openlibrary(lookup, isbn),
        "google": lambda: next(iter(google(lookup, "isbn:" + isbn, isbn)), {}),
    }
    requested_filter = None if requested_fields is None else set(requested_fields)
    allowed = set(METADATA_FIELDS) | {"cover_url"}
    if requested_filter is not None and not requested_filter <= allowed:
        raise ValidationError("A seleção de campos é inválida.")
    requested_metadata = {
        field
        for field in METADATA_FIELDS
        if missing(result.get(field)) and (requested_filter is None or field in requested_filter)
    }
    candidates: list[dict[str, Any]] = []
    queried: set[str] = set()
    provider_attempts: list[dict[str, Any]] = []
    provider_candidates: dict[str, dict[str, Any]] = {}
    provider_call_sequence: list[str] = []
    cover_probe_results: dict[str, str] = {}

    def fetch(source: str) -> dict[str, Any]:
        queried.add(source)
        provider_call_sequence.append(source)
        event_start = len(getattr(lookup, "request_events", []))
        extra = sources[source]()
        events = getattr(lookup, "request_events", [])[event_start:]
        event_outcomes = [event.get("outcome") for event in events]
        if extra and any(
            outcome
            in {
                "http_429",
                "transport_failure",
                "http_error",
                "invalid_response",
                "deadline_exceeded",
            }
            for outcome in event_outcomes
        ):
            audit_outcome = "match_with_provider_failure"
        elif any(outcome == "http_429" for outcome in event_outcomes):
            audit_outcome = "http_429"
        elif any(outcome == "suppressed" for outcome in event_outcomes):
            audit_outcome = "consultation_suppressed"
        elif any(
            outcome in {"transport_failure", "http_error", "invalid_response", "deadline_exceeded"}
            for outcome in event_outcomes
        ):
            audit_outcome = "provider_failure"
        elif extra:
            audit_outcome = "match"
        elif source in getattr(lookup, "isbn_mismatches", set()):
            audit_outcome = "isbn_mismatch"
        elif not events:
            audit_outcome = "cache_or_no_http_request"
        else:
            audit_outcome = "no_result"
        effective_http_requests = sum(
            event.get("outcome")
            in {
                "successful",
                "http_error",
                "not_found",
                "http_429",
                "transport_failure",
                "invalid_response",
            }
            for event in events
        )
        consultation = (
            "circuit_suppressed"
            if events and all(event.get("outcome") == "suppressed" for event in events)
            else "http_request"
            if effective_http_requests
            else "not_consulted"
            if any(event.get("outcome") == "deadline_exceeded" for event in events)
            else "cache_or_no_http_request"
        )
        provider_attempts.append(
            {
                "provider": source,
                "outcome": audit_outcome,
                "consultation": consultation,
                "effective_http_requests": effective_http_requests,
                "suppressed_requests": sum(
                    event.get("outcome") == "suppressed" for event in events
                ),
            }
        )
        if extra:
            provider_candidates[source] = extra
        if hasattr(lookup, "provider_outcomes"):
            if extra:
                lookup.provider_outcomes[source] = "match"
            elif source in getattr(lookup, "isbn_mismatches", set()):
                lookup.provider_outcomes[source] = "isbn_mismatch"
            elif audit_outcome == "http_429":
                lookup.provider_outcomes[source] = "http_429"
            elif audit_outcome == "consultation_suppressed":
                lookup.provider_outcomes[source] = "suppressed"
            elif source in getattr(lookup, "provider_failures", {}):
                lookup.provider_outcomes[source] = "failure"
            else:
                lookup.provider_outcomes[source] = "no_match"
        if extra:
            candidates.append(extra)
            if not result.get("source"):
                result.update(source=extra["source"], source_id=extra["source_id"])
        return extra

    while requested_metadata:
        needed: list[str] = []
        for field in METADATA_FIELDS:
            if field not in requested_metadata:
                continue
            priorities = priority
            selected = resolve_candidates(candidates, isbn, {field}).get(field)
            selected_source = selected[1]["source"] if selected else ""
            selected_rank = (
                priorities.index(selected_source) if selected_source in priorities else None
            )
            required = priorities[: selected_rank + 1] if selected_rank is not None else priorities
            needed.extend(source for source in required if source not in queried)
        next_source = next((source for source in needed if source in sources), None)
        if next_source is None:
            break
        fetch(next_source)

    resolved = resolve_candidates(candidates, isbn, requested_metadata)
    for field, (value, origin) in resolved.items():
        if field == "cover_url":
            continue
        result[field] = value
        alternatives: list[str] = []
        for extra in candidates:
            alternative_source = _provider_for(extra, field)
            alternative_value = _provider_value(field, extra.get(field))
            if (
                not alternative_value
                or alternative_source == origin.get("source")
                or alternative_value == value
            ):
                continue
            rendered = (
                "; ".join(alternative_value)
                if isinstance(alternative_value, list)
                else str(alternative_value)
            )
            alternative = f"{alternative_source}: {rendered[:300]}"
            if alternative not in alternatives and len(alternatives) < 4:
                alternatives.append(alternative)
        if alternatives:
            origin["alternatives"] = alternatives
        result.setdefault("provenance", {})[field] = origin

    if (requested_filter is None or "cover_url" in requested_filter) and not result.get(
        "cover_url"
    ):
        for source in priority:
            if source not in queried:
                fetch(source)
            extra = next(
                (
                    item
                    for item in candidates
                    if _provider_for(item, "cover_url") == source and item.get("cover_url")
                ),
                {},
            )
            if not extra:
                continue
            event_start = len(getattr(lookup, "request_events", []))
            image = lookup.image(extra["cover_url"]) if validate_cover else extra["cover_url"]
            if image:
                origin = extra.get("provenance", {}).get("cover_url", {})
                result["cover_url"] = image
                result.setdefault("provenance", {})["cover_url"] = {**origin, "url": image}
                cover_probe_results[source] = (
                    "candidate_valid" if validate_cover else "candidate_unvalidated"
                )
                break
            image_events = getattr(lookup, "request_events", [])[event_start:]
            outcomes = {event.get("outcome") for event in image_events}
            if "http_429" in outcomes:
                cover_probe_results[source] = "http_429"
            elif "suppressed" in outcomes:
                cover_probe_results[source] = "consultation_suppressed"
            elif outcomes & {
                "transport_failure",
                "http_error",
                "invalid_response",
                "deadline_exceeded",
            }:
                cover_probe_results[source] = "provider_failure"
            else:
                cover_probe_results[source] = "not_found"

    field_provider_results: dict[str, list[dict[str, Any]]] = {}
    actual_attempts = {str(attempt["provider"]): attempt for attempt in provider_attempts}
    for field in (*METADATA_FIELDS, "cover_url"):
        attempts = []
        selected = resolve_candidates(candidates, isbn, {field}).get(field)
        selected_provider = str(selected[1].get("source") or "") if selected else ""
        if field == "cover_url" and result.get("cover_url"):
            selected_provider = str(
                result.get("provenance", {}).get("cover_url", {}).get("source") or ""
            )
        selected_rank = priority.index(selected_provider) if selected_provider in priority else None
        for provider_rank, provider in enumerate(priority):
            attempt = actual_attempts.get(provider)
            if field == "cover_url":
                cover_item = provider_candidates.get(provider, {})
                raw_cover = cover_item.get("cover_url")
                if own_cover:
                    attempts.append(
                        {
                            "provider": provider,
                            "outcome": "optimization_skipped",
                            "consultation": (
                                "provider_called_for_other_fields"
                                if attempt
                                else "skipped_optimization"
                            ),
                            "candidate_value": None,
                            "candidate_validation": "not_evaluated_existing_value",
                            "selected": False,
                            "qualitative_review": "not_performed",
                            "reason": "field_already_present",
                        }
                    )
                    continue
                if provider in cover_probe_results:
                    outcome = cover_probe_results[provider]
                    consultation = (
                        "circuit_suppressed"
                        if outcome == "consultation_suppressed"
                        else "http_request"
                    )
                    attempts.append(
                        {
                            "provider": provider,
                            "outcome": outcome,
                            "consultation": consultation,
                            "candidate_value": raw_cover,
                            "candidate_validation": (
                                "verified_image"
                                if outcome == "candidate_valid"
                                else "pending_strict_validation"
                                if outcome == "candidate_unvalidated"
                                else "image_not_verified"
                            ),
                            "selected": outcome == "candidate_valid",
                            "qualitative_review": "not_performed",
                            "reason": outcome,
                        }
                    )
                elif selected_rank is not None and provider_rank > selected_rank:
                    attempts.append(
                        {
                            "provider": provider,
                            "outcome": "optimization_skipped",
                            "consultation": (
                                "provider_called_for_other_fields"
                                if attempt
                                else "skipped_optimization"
                            ),
                            "candidate_value": raw_cover,
                            "candidate_validation": "not_verified_optimization_skipped",
                            "selected": False,
                            "qualitative_review": "not_performed",
                            "reason": "higher_priority_cover_found",
                        }
                    )
                elif attempt is not None:
                    if attempt["outcome"] == "http_429":
                        outcome, reason = "http_429", "provider_rate_limited"
                    elif attempt["outcome"] == "consultation_suppressed":
                        outcome, reason = "consultation_suppressed", "host_circuit_open"
                    elif attempt["outcome"] in {
                        "provider_failure",
                        "match_with_provider_failure",
                    }:
                        outcome, reason = "provider_failure", "provider_request_failed"
                    elif attempt["outcome"] == "isbn_mismatch":
                        outcome, reason = "isbn_mismatch", "provider_record_isbn_mismatch"
                    else:
                        outcome, reason = "not_found", "provider_returned_no_cover_url"
                    attempts.append(
                        {
                            "provider": provider,
                            "outcome": outcome,
                            "consultation": str(attempt["consultation"]),
                            "candidate_value": raw_cover,
                            "candidate_validation": "not_available",
                            "selected": False,
                            "qualitative_review": "not_performed",
                            "reason": reason,
                        }
                    )
                else:
                    attempts.append(
                        {
                            "provider": provider,
                            "outcome": "not_consulted",
                            "consultation": "not_consulted",
                            "candidate_value": raw_cover,
                            "candidate_validation": "not_evaluated",
                            "selected": False,
                            "qualitative_review": "not_performed",
                            "reason": "provider_not_needed_for_cover",
                        }
                    )
                continue
            item = provider_candidates.get(provider)
            raw = item.get(field) if item else None
            raw_present = raw not in (None, "", [])
            normalized = _provider_value(field, raw) if raw_present else None
            has_candidate = normalized not in (None, "", [])
            selected_candidate = (
                has_candidate and provider == selected_provider and field in requested_metadata
            )
            if field not in requested_metadata:
                outcome = "optimization_skipped"
                reason = "field_already_present"
                consultation = (
                    "provider_called_for_other_fields" if attempt else "skipped_optimization"
                )
            elif selected_rank is not None and provider_rank > selected_rank:
                outcome = "optimization_skipped"
                reason = "higher_priority_candidate_found"
                consultation = (
                    "provider_called_for_other_fields" if attempt else "skipped_optimization"
                )
            elif has_candidate:
                outcome = "candidate_valid"
                reason = "selected" if selected_candidate else "valid_candidate_not_selected"
                consultation = (
                    str(attempt["consultation"]) if attempt else "cache_or_no_http_request"
                )
            elif raw_present:
                outcome = "invalid_value"
                reason = "provider_value_rejected_by_normalization_or_field_limits"
                consultation = (
                    str(attempt["consultation"]) if attempt else "cache_or_no_http_request"
                )
            elif attempt is None:
                outcome = "not_consulted"
                reason = "provider_not_needed_for_remaining_fields"
                consultation = "not_consulted"
            elif attempt["outcome"] == "isbn_mismatch":
                outcome = "isbn_mismatch"
                reason = "provider_record_isbn_mismatch"
                consultation = str(attempt["consultation"])
            elif attempt["outcome"] == "http_429":
                outcome = "http_429"
                reason = "provider_rate_limited"
                consultation = str(attempt["consultation"])
            elif attempt["outcome"] == "consultation_suppressed":
                outcome = "consultation_suppressed"
                reason = "host_circuit_open"
                consultation = str(attempt["consultation"])
            elif attempt["outcome"] in {"provider_failure", "match_with_provider_failure"}:
                outcome = "provider_failure"
                reason = "provider_request_failed"
                consultation = str(attempt["consultation"])
            else:
                outcome = "not_found"
                reason = "provider_returned_no_candidate_for_field"
                consultation = str(attempt["consultation"])
            attempts.append(
                {
                    "provider": provider,
                    "outcome": outcome,
                    "consultation": consultation,
                    "candidate_value": (
                        None
                        if field not in requested_metadata
                        else normalized
                        if has_candidate
                        else raw
                        if raw_present
                        else None
                    ),
                    "candidate_validation": (
                        "not_evaluated_existing_value"
                        if field not in requested_metadata
                        else "valid"
                        if has_candidate
                        else "invalid"
                        if raw_present
                        else "no_candidate"
                    ),
                    "selected": selected_candidate,
                    "qualitative_review": "not_performed",
                    "reason": reason,
                }
            )
        field_provider_results[field] = attempts
    lookup.provider_attempts = provider_attempts
    lookup.field_provider_results = field_provider_results
    lookup.provider_call_sequence = provider_call_sequence
    return result


def search_books(
    query: str, *, sandbox_mode: bool = False, lookup: Lookup | None = None
) -> list[dict[str, Any]]:
    query = trim_isbn_whitespace(query)[:200]
    if len(query) < 2:
        raise ValidationError("Informe pelo menos dois caracteres.")
    explicit_isbn = query.lower().startswith("isbn:")
    raw_isbn = trim_isbn_whitespace(query[5:]) if explicit_isbn else query
    compact_isbn = ISBN_SEPARATORS.sub("", raw_isbn).upper()
    isbn_shaped = len(compact_isbn) in {10, 13} and bool(re.fullmatch(r"[0-9X]+", compact_isbn))
    isbn = normalized_identifier(raw_isbn) if explicit_isbn or isbn_shaped else ""
    if (explicit_isbn or isbn_shaped) and not isbn:
        raise ValidationError("ISBN inválido. Confira o código.")
    lookup = lookup or Lookup(sandbox_mode=sandbox_mode)
    if isbn:
        result = enrich_book({"isbn": isbn}, lookup)
        if result.get("title"):
            return [result]
    else:
        response = lookup.json(
            "https://openlibrary.org/search.json",
            {
                "q": query,
                "limit": 12,
                "lang": "pt",
                "fields": "key,title,author_name,author_key,cover_i,editions,editions.key",
            },
        )
        # Reserve Google's discovery request before fetching edition details.
        google_results = google(lookup, query, "")
        results = []
        detail_requests = 0
        for item in objects(response.get("docs")):
            if not isinstance(item.get("title"), str) or not item["title"]:
                continue
            editions = item.get("editions")
            found = False
            for entry in objects(editions.get("docs") if isinstance(editions, dict) else None):
                key = entry.get("key")
                if (
                    detail_requests >= 4
                    or not isinstance(key, str)
                    or not re.fullmatch(r"/books/OL[0-9]+M", key)
                ):
                    continue
                detail_requests += 1
                detail = lookup.json("https://openlibrary.org" + key + ".json", {})
                if (
                    detail.get("key") != key
                    or not isinstance(detail.get("title"), str)
                    or not detail["title"]
                ):
                    continue
                result = edition_data(detail)
                # Work authors are only a fallback; an edition may credit different authors.
                author_keys = [
                    author["key"]
                    for author in objects(detail.get("authors"))
                    if isinstance(author.get("key"), str)
                    and re.fullmatch(r"/authors/OL[0-9]+A", author["key"])
                ]
                work_authors = item.get("author_key")
                if (
                    author_keys
                    and isinstance(work_authors, list)
                    and set(author_keys)
                    != {f"/authors/{k}" for k in work_authors if isinstance(k, str)}
                ):
                    result["authors"] = ["Autoria desconhecida"]
                else:
                    result["authors"] = strings(item.get("author_name")) or ["Autoria desconhecida"]
                result["provenance"]["authors"] = {
                    "source": "openlibrary",
                    "source_id": str(item.get("key") or ""),
                }
                results.append(result)
                found = True
            if not found:
                cover_id = item.get("cover_i")
                results.append(
                    candidate(
                        {
                            "title": item["title"],
                            "authors": strings(item.get("author_name")) or ["Autoria desconhecida"],
                            "isbn": "",
                            "year": "",
                            "cover_url": f"https://covers.openlibrary.org/b/id/{cover_id}-M.jpg?default=false"
                            if type(cover_id) is int and cover_id > 0
                            else "",
                        },
                        "openlibrary",
                        str(item.get("key") or ""),
                    )
                )
        unique = []
        seen = set()
        for result in results + google_results:
            identity = result.get("isbn") or (result["source"], result["source_id"])
            if identity not in seen:
                unique.append(result)
                seen.add(identity)
        if unique:
            return unique[:24]
    if lookup.failures or any(
        event.get("reason") in {"budget", "circuit", "concurrency"}
        for event in lookup.request_events
    ):
        raise ValidationError(
            "A busca externa está indisponível. Tente novamente ou cadastre manualmente."
        )
    return []
