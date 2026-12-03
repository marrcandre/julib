import httpx
import pytest

from library import providers
from library.rate_limit import HostRateLimiter


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def wall(self):
        return 1_000.0 + self.now


def test_requests_to_same_host_wait_minimum_interval_with_monotonic_time():
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)

    assert limiter.before_request("openlibrary.org") is True
    assert limiter.before_request("openlibrary.org") is True

    assert clock.sleeps == [1.0]
    assert clock.now == 1.0


def test_requests_to_different_hosts_do_not_share_waits():
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)

    assert limiter.before_request("openlibrary.org") is True
    assert limiter.before_request("googleapis.com") is True

    assert clock.sleeps == []
    assert clock.now == 0.0


def test_retry_after_delta_is_applied_before_next_request():
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    assert limiter.before_request("openlibrary.org") is True

    limiter.observe_response("openlibrary.org", 429, {"Retry-After": "2"})

    assert limiter.before_request("openlibrary.org") is True
    assert clock.sleeps == [2.0]
    assert limiter.events[0]["retry_after_seconds"] == 2.0


def test_retry_after_http_date_uses_wall_clock_only_for_conversion():
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    assert limiter.before_request("openlibrary.org") is True

    limiter.observe_response(
        "openlibrary.org",
        429,
        {"Retry-After": "Thu, 01 Jan 1970 00:16:42 GMT"},
    )

    assert limiter.before_request("openlibrary.org") is True
    assert clock.sleeps == [2.0]


def test_retry_after_over_sixty_seconds_suspends_only_the_host_for_the_run():
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)

    limiter.observe_response("openlibrary.org", 429, {"Retry-After": "61"})

    assert limiter.before_request("openlibrary.org") is False
    assert limiter.suspension_reason("openlibrary.org") == "retry_after_exceeds_limit"
    assert limiter.before_request("googleapis.com") is True
    assert clock.sleeps == []


def test_first_429_without_retry_after_uses_cooldown_then_second_suspends_host():
    clock = FakeTime()
    limiter = HostRateLimiter(
        fallback_429_cooldown=7,
        clock=clock.monotonic,
        sleep=clock.sleep,
        wall_clock=clock.wall,
    )
    assert limiter.before_request("openlibrary.org") is True
    limiter.observe_response("openlibrary.org", 429, {})
    assert limiter.events[-1]["cooldown_seconds"] == 7
    assert limiter.before_request("openlibrary.org") is True
    assert clock.sleeps == [7.0]

    limiter.observe_response("openlibrary.org", 429, {"Retry-After": "12"})

    assert limiter.before_request("openlibrary.org") is False
    assert limiter.suspension_reason("openlibrary.org") == "repeated_http_429"
    assert limiter.before_request("brasilapi.com.br") is True


def test_invalid_retry_after_uses_fallback_and_wait_is_accumulated_per_host():
    clock = FakeTime()
    limiter = HostRateLimiter(
        fallback_429_cooldown=9,
        clock=clock.monotonic,
        sleep=clock.sleep,
        wall_clock=clock.wall,
    )
    limiter.observe_response("googleapis.com", 429, {"Retry-After": "invalid"})

    assert limiter.before_request("googleapis.com") is True
    assert limiter.wait_seconds_by_host["googleapis.com"] == 9
    assert limiter.wait_seconds_by_host.get("openlibrary.org", 0) == 0


def test_three_consecutive_transport_failures_suspend_only_affected_host_but_404_is_normal():
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    limiter.observe_response("openlibrary.org", 404, {})
    limiter.observe_failure("openlibrary.org")
    limiter.observe_failure("openlibrary.org")

    assert limiter.before_request("googleapis.com") is True
    assert limiter.suspension_reason("openlibrary.org") is None

    limiter.observe_failure("openlibrary.org")

    assert limiter.before_request("googleapis.com") is True
    assert limiter.suspension_reason("openlibrary.org") == "repeated_provider_failures"


def test_success_resets_consecutive_failure_count():
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    limiter.observe_failure("openlibrary.org")
    limiter.observe_failure("openlibrary.org")
    limiter.observe_response("openlibrary.org", 200, {})

    assert limiter.before_request("openlibrary.org") is True
    assert limiter.suspension_reason("openlibrary.org") is None


def test_interval_below_one_second_is_rejected():
    with pytest.raises(ValueError, match="1 segundo"):
        HostRateLimiter(min_interval=0.5)


def test_provider_hosts_remain_available_after_one_circuit_opens():
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    for _ in range(3):
        limiter.observe_failure("www.googleapis.com")

    assert providers.all_provider_hosts_suspended(limiter) is False

    for host in {"openlibrary.org", "brasilapi.com.br"}:
        for _ in range(3):
            limiter.observe_failure(host)

    assert providers.all_provider_hosts_suspended(limiter) is True


def test_lookup_records_effective_requests_429_and_host_suppression_without_retries(
    monkeypatch,
):
    clock = FakeTime()
    limiter = HostRateLimiter(
        fallback_429_cooldown=1,
        clock=clock.monotonic,
        sleep=clock.sleep,
        wall_clock=clock.wall,
    )
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        if "googleapis.com" in url:
            return httpx.Response(429, request=httpx.Request("GET", url))
        return httpx.Response(200, json={}, request=httpx.Request("GET", url))

    monkeypatch.setattr(providers, "bounded_get", fake_get)
    lookup = providers.Lookup(rate_limiter=limiter)
    lookup.json("https://www.googleapis.com/books/v1/volumes", {"q": "first"})
    lookup.json("https://www.googleapis.com/books/v1/volumes", {"q": "second"})
    lookup.json("https://www.googleapis.com/books/v1/volumes", {"q": "third"})
    lookup.json("https://brasilapi.com.br/api/isbn/v1/9788535914849", {"providers": "cbl"})

    google = lookup.request_metrics["google"]
    assert len(calls) == 3
    assert google["http_requests"] == 2
    assert google["http_429"] == 2
    assert google["suppressed_requests"] == 1
    assert google["technical_failures"] == 0
    assert lookup.request_metrics["cbl"]["successful_responses"] == 1
    assert lookup.request_sequence == ["google", "google", "cbl"]


def test_wait_for_shared_brasilapi_host_is_attributed_to_requesting_provider(monkeypatch):
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    monkeypatch.setattr(
        providers,
        "bounded_get",
        lambda url, **kwargs: httpx.Response(200, json={}, request=httpx.Request("GET", url)),
    )
    cbl_lookup = providers.Lookup(rate_limiter=limiter)
    mercado_lookup = providers.Lookup(rate_limiter=limiter)

    cbl_lookup.json("https://brasilapi.com.br/api/isbn/v1/9788535914849", {"providers": "cbl"})
    mercado_lookup.json(
        "https://brasilapi.com.br/api/isbn/v1/9788535914849",
        {"providers": "mercado-editorial"},
    )

    assert cbl_lookup.request_metrics["cbl"]["wait_seconds"] == 0
    assert mercado_lookup.request_metrics["mercado-editorial"]["wait_seconds"] == 1
    assert limiter.wait_seconds_by_host["brasilapi.com.br"] == 1


def test_429_diagnostic_is_allowlisted_and_redacts_api_key(monkeypatch):
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    url = "https://www.googleapis.com/books/v1/volumes"
    monkeypatch.setattr(
        providers,
        "bounded_get",
        lambda request_url, **kwargs: httpx.Response(
            429,
            json={
                "error": {
                    "code": 429,
                    "status": "RESOURCE_EXHAUSTED",
                    "message": "Quota exceeded for key "
                    + "AIzaSy"
                    + "abcdefghijklmnopqrstuvwxyz0123456789",
                    "errors": [{"reason": "rateLimitExceeded"}],
                }
            },
            request=httpx.Request("GET", request_url),
        ),
    )
    lookup = providers.Lookup(rate_limiter=limiter)

    lookup.json(url, {"q": "isbn:9780261102217"})

    diagnostic = lookup.request_events[-1]["diagnostic"]
    assert diagnostic["reason"] == "rateLimitExceeded"
    assert "AIzaSy" not in diagnostic["message"]
    assert lookup.request_events[-1]["endpoint"] == "/books/v1/volumes"


def test_malformed_429_diagnostic_cannot_prevent_retry_after_cooldown(monkeypatch):
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    url = "https://www.googleapis.com/books/v1/volumes"
    monkeypatch.setattr(
        providers,
        "bounded_get",
        lambda request_url, **kwargs: httpx.Response(
            429,
            headers={"Retry-After": "7"},
            json={"error": {"code": 429, "errors": None}},
            request=httpx.Request("GET", request_url),
        ),
    )
    lookup = providers.Lookup(rate_limiter=limiter)

    lookup.json(url, {"q": "test"})

    assert limiter.events[0]["retry_after_seconds"] == 7
    assert lookup.request_events[-1]["status_code"] == 429


def test_three_invalid_json_responses_suspend_the_host(monkeypatch):
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    url = "https://openlibrary.org/api/books"
    monkeypatch.setattr(
        providers,
        "bounded_get",
        lambda request_url, **kwargs: httpx.Response(
            200, content=b"not-json", request=httpx.Request("GET", request_url)
        ),
    )

    for _ in range(3):
        providers.Lookup(rate_limiter=limiter).json(url, {"q": "bad"})
        clock.sleep(1)

    assert limiter.suspension_reason("openlibrary.org") == "repeated_provider_failures"


def test_transport_diagnostic_records_exception_type_without_message(monkeypatch):
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    url = "https://openlibrary.org/api/books"

    def timeout(request_url, **kwargs):
        raise httpx.ConnectTimeout(
            "private host details", request=httpx.Request("GET", request_url)
        )

    monkeypatch.setattr(providers, "bounded_get", timeout)
    lookup = providers.Lookup(rate_limiter=limiter)

    lookup.json(url, {"q": "isbn:9780261102217"})

    event = lookup.request_events[-1]
    assert event["outcome"] == "transport_failure"
    assert event["diagnostic"]["exception_type"] == "ConnectTimeout"
    assert "private host details" not in str(event)


def test_sandbox_blocks_cloudinary_redirect_at_each_request_boundary(monkeypatch):
    calls = []

    def response(url, **kwargs):
        calls.append(url)
        return httpx.Response(
            302,
            headers={"location": "https://res.cloudinary.com/private/image"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", response)
    lookup = providers.Lookup(sandbox_mode=True)

    assert lookup.image("https://covers.openlibrary.org/b/id/42-M.jpg") == ""
    assert len(calls) == 1
    assert lookup.request_events[-1]["reason"] == "sandbox_cloudinary_disabled"


def test_expired_book_deadline_is_reported_as_inconclusive_without_http(monkeypatch):
    monkeypatch.setattr(
        providers,
        "bounded_get",
        lambda *args, **kwargs: pytest.fail("deadline deve impedir consulta"),
    )
    lookup = providers.Lookup()
    lookup.deadline = 0

    assert lookup.json("https://openlibrary.org/api/books", {"q": "test"}) == {}
    assert lookup.request_metrics["openlibrary"]["deadline_exhaustions"] == 1
    assert lookup.request_events[-1]["outcome"] == "deadline_exceeded"


def test_invalid_json_is_reported_as_provider_failure(monkeypatch):
    url = "https://openlibrary.org/api/books"
    monkeypatch.setattr(
        providers,
        "bounded_get",
        lambda request_url, **kwargs: httpx.Response(
            200, content=b"not-json", request=httpx.Request("GET", request_url)
        ),
    )
    lookup = providers.Lookup()

    assert lookup.json(url, {"q": "test"}) == {}
    assert lookup.request_events[-1]["outcome"] == "invalid_response"
    assert lookup.request_metrics["openlibrary"]["technical_failures"] == 1


def test_cover_429_remains_inconclusive_for_cover_field(monkeypatch):
    monkeypatch.setattr(providers, "openlibrary", lambda *args: {})
    monkeypatch.setattr(providers, "google", lambda *args: [])
    monkeypatch.setattr(
        providers,
        "brazil",
        lambda lookup, isbn, provider: (
            providers.candidate(
                {"cover_url": "https://covers.openlibrary.org/b/id/42-M.jpg"},
                "brasilapi",
                isbn,
                origin=provider,
            )
            if provider == "cbl"
            else {}
        ),
    )
    monkeypatch.setattr(
        providers,
        "bounded_get",
        lambda url, **kwargs: httpx.Response(429, request=httpx.Request("GET", url)),
    )
    lookup = providers.Lookup(
        rate_limiter=HostRateLimiter(fallback_429_cooldown=1), sandbox_mode=True
    )
    base = {
        "isbn": "9788535914849",
        "title": "Title",
        "authors": ["Author"],
        "publisher": "Publisher",
        "year": "2020",
        "language": "pt",
        "page_count": 100,
        "edition": "1",
        "subtitle": "Subtitle",
        "description": "Description",
        "subjects": ["Subject"],
    }

    providers.enrich_book(base, lookup)

    assert (
        next(
            item for item in lookup.field_provider_results["cover_url"] if item["provider"] == "cbl"
        )["outcome"]
        == "http_429"
    )
    cover_attempt = next(
        item for item in lookup.field_provider_results["cover_url"] if item["provider"] == "cbl"
    )
    assert {"candidate_value", "selected", "qualitative_review"} <= set(cover_attempt)


def test_cover_search_http_429_without_returned_url_is_not_reported_not_found(monkeypatch):
    monkeypatch.setattr(providers, "openlibrary", lambda *args: {})
    monkeypatch.setattr(providers, "google", lambda *args: [])

    def failed_brazil(lookup, isbn, provider):
        lookup.json(
            "https://brasilapi.com.br/api/isbn/v1/" + isbn,
            {"providers": provider},
        )
        return {}

    monkeypatch.setattr(providers, "brazil", failed_brazil)
    monkeypatch.setattr(
        providers,
        "bounded_get",
        lambda url, **kwargs: httpx.Response(429, request=httpx.Request("GET", url)),
    )
    lookup = providers.Lookup(
        rate_limiter=HostRateLimiter(fallback_429_cooldown=1), sandbox_mode=True
    )
    base = {
        "isbn": "9788535914849",
        "title": "Title",
        "authors": ["Author"],
        "publisher": "Publisher",
        "year": "2020",
        "language": "pt",
        "page_count": 100,
        "edition": "1",
        "subtitle": "Subtitle",
        "description": "Description",
        "subjects": ["Subject"],
    }

    providers.enrich_book(base, lookup)

    cbl_cover_attempt = next(
        item for item in lookup.field_provider_results["cover_url"] if item["provider"] == "cbl"
    )
    assert cbl_cover_attempt["outcome"] == "http_429"
    assert cbl_cover_attempt["candidate_value"] is None
    assert cbl_cover_attempt["selected"] is False
