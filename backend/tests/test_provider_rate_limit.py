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


@pytest.mark.django_db
def test_http_budget_counts_cache_misses_and_every_image_redirect(settings, monkeypatch):
    from library.enrichment_controls import EnrichmentControls
    from library.models import EnrichmentControlState

    settings.ENRICHMENT_HTTP_DAILY_BUDGETS = {"openlibrary.org": 1}
    calls = []

    def respond(url, **kwargs):
        calls.append(url)
        if "covers.openlibrary" in url:
            return httpx.Response(
                302,
                headers={"location": "https://ia800100.us.archive.org/download/book.jpg"},
                request=httpx.Request("GET", url),
            )
        if "archive.org" in url:
            return httpx.Response(
                200,
                headers={"Content-Type": "image/jpeg"},
                content=b"x" * 100,
                request=httpx.Request("GET", url),
            )
        return httpx.Response(200, json={"title": "Obra"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(providers, "bounded_get", respond)
    first = providers.Lookup(controls=EnrichmentControls())
    second = providers.Lookup(controls=EnrichmentControls())
    url = "https://openlibrary.org/search.json"
    assert first.json(url, {"q": "A"}) == {"title": "Obra"}
    assert second.json(url, {"q": "A"}) == {"title": "Obra"}
    assert second.json(url, {"q": "B"}) == {}
    assert second.request_events[-1]["reason"] == "budget"
    assert second.image("https://covers.openlibrary.org/b/id/1-L.jpg").endswith("/book.jpg")
    assert len(calls) == 3
    assert dict(
        EnrichmentControlState.objects.filter(key__startswith="provider:").values_list(
            "key", "requests"
        )
    ) == {
        "provider:openlibrary.org": 1,
        "provider:covers.openlibrary.org": 1,
        "provider:ia800100.us.archive.org": 1,
    }


@pytest.mark.django_db
def test_search_handlers_share_429_without_pacing_and_preserve_fallback(monkeypatch):
    from library import api, schemas
    from library.models import EnrichmentControlState

    calls = []
    monkeypatch.setattr(api, "require_library", lambda request: object())

    def respond(url, **kwargs):
        host = httpx.URL(url).host
        calls.append(host)
        if host == "openlibrary.org":
            return httpx.Response(
                429, headers={"Retry-After": "7"}, request=httpx.Request("GET", url)
            )
        return httpx.Response(200, json={}, request=httpx.Request("GET", url))

    monkeypatch.setattr(providers, "bounded_get", respond)
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError, match="indisponível"):
        api.search(None, "Obra")
    api.enrich_search(None, schemas.BookIn(title="Obra", authors=["Autora"], isbn="9780261102217"))
    assert calls == [
        "openlibrary.org",
        "www.googleapis.com",
        "www.googleapis.com",
        "brasilapi.com.br",
        "brasilapi.com.br",
    ]
    row = EnrichmentControlState.objects.get(pk="provider:openlibrary.org")
    assert row.requests == row.rate_limits == 1
    assert row.blocked_until >= row.updated_at


def test_unavailable_controls_suppress_external_io_and_preserve_cached_data(monkeypatch):
    from library.enrichment_controls import ControlUnavailable, EnrichmentControls

    def unavailable(*args, **kwargs):
        raise ControlUnavailable()

    url = "https://openlibrary.org/search.json"
    monkeypatch.setattr(
        providers,
        "bounded_get",
        lambda url, **kwargs: httpx.Response(
            200, json={"title": "Em cache"}, request=httpx.Request("GET", url)
        ),
    )
    providers.Lookup().json(url, {"q": "A"})
    monkeypatch.setattr(EnrichmentControls, "reserve_http", unavailable)
    monkeypatch.setattr(providers, "bounded_get", lambda *a, **kw: pytest.fail("I/O sem reserva"))
    lookup = providers.Lookup(controls=EnrichmentControls(), paced=True)
    assert lookup.json(url, {"q": "A"}) == {"title": "Em cache"}
    assert lookup.json(url, {"q": "B"}) == {}
    assert lookup.control_unavailable
    assert lookup.request_events[-1]["reason"] == "enrichment_controls_unavailable"


@pytest.mark.django_db
def test_shared_pacing_uses_deadline_and_never_sleeps_on_unpaced_calls(monkeypatch):
    from datetime import UTC, datetime

    from library.enrichment_controls import EnrichmentControls

    clock = FakeTime()
    store = EnrichmentControls(clock=lambda: datetime.fromtimestamp(clock.wall(), UTC))
    url = "https://openlibrary.org/search.json"
    calls = []

    def respond(url, **kwargs):
        calls.append(clock.now)
        return httpx.Response(200, json={}, request=httpx.Request("GET", url))

    monkeypatch.setattr(providers, "bounded_get", respond)
    normal = providers.Lookup(controls=store, clock=clock.monotonic, sleep=clock.sleep)
    paced = providers.Lookup(controls=store, paced=True, clock=clock.monotonic, sleep=clock.sleep)
    normal.json(url, {})
    normal.json(url, {})
    paced.json(url, {})
    paced.deadline = 1.5
    paced.json(url, {})
    assert calls == [0.0, 0.0, 1.0]
    assert clock.sleeps == [1.0]
    assert paced.deadline == 1.5
    assert paced.request_events[-1]["reason"] == "pacing"


@pytest.mark.django_db
def test_repeated_invalid_json_opens_shared_circuit_across_lookups(monkeypatch):
    from library.enrichment_controls import EnrichmentControls

    calls = []

    def malformed(url, **kwargs):
        calls.append(url)
        return httpx.Response(200, content=b"invalid", request=httpx.Request("GET", url))

    monkeypatch.setattr(providers, "bounded_get", malformed)
    for _ in range(4):
        lookup = providers.Lookup(controls=EnrichmentControls())
        assert lookup.json("https://openlibrary.org/api/books", {}) == {}
    assert len(calls) == 3
    assert lookup.request_events[-1]["reason"] == "circuit"


def test_local_limiter_does_not_extend_book_deadline(monkeypatch):
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    lookup = providers.Lookup(rate_limiter=limiter, clock=clock.monotonic)
    calls = []

    def rate_limited(url, **kwargs):
        calls.append(url)
        return httpx.Response(429, headers={"Retry-After": "20"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(providers, "bounded_get", rate_limited)
    lookup.json("https://openlibrary.org/api/books", {})
    lookup.json("https://openlibrary.org/api/books", {})
    assert len(calls) == 1
    assert clock.sleeps == []
    assert lookup.deadline == 18


@pytest.mark.django_db
def test_shared_http_date_and_usage_are_scoped_to_host_and_operation(monkeypatch):
    from datetime import UTC, datetime

    from library.enrichment_controls import EnrichmentControls

    clock = FakeTime()
    controls = EnrichmentControls(clock=lambda: datetime.fromtimestamp(clock.wall(), UTC))
    lookup = providers.Lookup(controls=controls, wall_clock=clock.wall)
    other = providers.Lookup(controls=controls)
    url = "https://brasilapi.com.br/api/isbn/v1/9788535914849"

    def limited(url, **kwargs):
        return httpx.Response(
            429,
            headers={"Retry-After": "Thu, 01 Jan 1970 00:16:47 GMT"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", limited)

    lookup.json(url, {"providers": "cbl"})
    other.json(url, {"providers": "mercado-editorial"})
    assert other.request_events[-1]["retry_after_seconds"] == 7
    assert lookup.usage_summary == [
        {
            "provider": "cbl",
            "host": "brasilapi.com.br",
            "http_requests": 1,
            "http_429": 1,
            "suppressed_requests": 0,
            "wait_seconds": 0.0,
        }
    ]
    assert other.usage_summary == [
        {
            "provider": "mercado-editorial",
            "host": "brasilapi.com.br",
            "http_requests": 0,
            "http_429": 0,
            "suppressed_requests": 1,
            "wait_seconds": 0.0,
        }
    ]


def test_store_failure_after_dispatch_suppresses_later_uncached_requests(monkeypatch):
    from library.enrichment_controls import ControlUnavailable, EnrichmentControls

    def unavailable(*args, **kwargs):
        raise ControlUnavailable()

    calls = []

    def respond(url, **kwargs):
        calls.append(url)
        return httpx.Response(200, json={}, request=httpx.Request("GET", url))

    monkeypatch.setattr(EnrichmentControls, "reserve_http", lambda *args, **kwargs: True)
    monkeypatch.setattr(EnrichmentControls, "record_response", unavailable)
    monkeypatch.setattr(providers, "bounded_get", respond)
    lookup = providers.Lookup(controls=EnrichmentControls())
    for _ in range(2):
        lookup.json("https://openlibrary.org/search.json", {})
    assert len(calls) == 1
    assert lookup.control_unavailable
    assert lookup.failures >= 1


@pytest.mark.django_db
def test_command_debits_provider_budget_before_search(monkeypatch):
    from io import StringIO

    from django.core.management import call_command

    from library.models import Book, EnrichmentControlState, Library

    library = Library.objects.create(name="Fixture")
    Book.objects.create(library=library, title="Obra", isbn="9788535914849", authors=["Autora"])
    calls = []

    def respond(url, **kwargs):
        calls.append(url)
        return httpx.Response(404, request=httpx.Request("GET", url))

    monkeypatch.setattr(providers, "bounded_get", respond)
    call_command("enrich_books", library=library.pk, delay=0, stdout=StringIO())
    assert calls
    assert sum(
        EnrichmentControlState.objects.filter(key__startswith="provider:").values_list(
            "requests", flat=True
        )
    ) == len(calls)


@pytest.mark.django_db(transaction=True)
def test_contended_reservation_returns_within_lookup_deadline(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from uuid import uuid4

    from django.db import connections, transaction

    from library.enrichment_controls import EnrichmentControls
    from library.models import EnrichmentControlState

    host = "openlibrary.org"
    initial = EnrichmentControls()
    nonce = uuid4()
    initial.reserve_http(nonce, 1, host, paced=False)
    initial.record_response(nonce, 1, host, 200)
    entered = Event()

    def worker():
        try:
            lookup = providers.Lookup.shared()
            # The caller has already consumed most of its 18-second deadline.
            lookup.deadline -= 17.9
            entered.set()
            lookup.json("https://openlibrary.org/search.json", {})
            return lookup
        finally:
            connections.close_all()

    monkeypatch.setattr(
        providers, "bounded_get", lambda *a, **kw: pytest.fail("request after deadline")
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            EnrichmentControlState.objects.select_for_update().get(key=f"provider:{host}")
            result = pool.submit(worker)
            assert entered.wait(2)
            # Crucially, the worker must finish while this lock is still held.
            lookup = result.result(timeout=2)
    assert lookup.usage_summary[0]["http_requests"] == 0
    assert EnrichmentControlState.objects.get(key=f"provider:{host}").requests == 1


@pytest.mark.django_db(transaction=True)
def test_contended_response_recording_returns_within_lookup_deadline(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.db import connections, transaction

    from library.models import EnrichmentControlState

    dispatched, locked = Event(), Event()
    url = "https://openlibrary.org/search.json"

    def worker():
        try:
            lookup = providers.Lookup.shared()
            lookup.deadline -= 17.5
            lookup.json(url, {})
            return lookup
        finally:
            connections.close_all()

    def respond(url, **kwargs):
        dispatched.set()
        assert locked.wait(2)
        return httpx.Response(429, request=httpx.Request("GET", url))

    monkeypatch.setattr(providers, "bounded_get", respond)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(worker)
        assert dispatched.wait(2)
        with transaction.atomic():
            EnrichmentControlState.objects.select_for_update().get(key="provider:openlibrary.org")
            locked.set()
            lookup = result.result(timeout=2)
    assert lookup.control_unavailable
    assert lookup.usage_summary[0]["http_requests"] == 1
    assert EnrichmentControlState.objects.get(key="provider:openlibrary.org").requests == 1


@pytest.mark.parametrize("value", ["-2", "+3", "1.5", "1e8", "1 Jan 1970 00:16:42"])
def test_malformed_retry_after_uses_configured_fallback(value):
    clock = FakeTime()
    limiter = HostRateLimiter(fallback_429_cooldown=9, clock=clock.monotonic, sleep=clock.sleep)
    limiter.observe_response("openlibrary.org", 429, {"Retry-After": value})
    assert limiter.events[-1]["retry_after_valid"] is False
    assert limiter.before_request("openlibrary.org")
    assert clock.sleeps == [9]


@pytest.mark.django_db(transaction=True)
def test_sandbox_command_stops_when_enabled_providers_are_suspended(
    tmp_path, monkeypatch, settings
):
    import json
    from io import StringIO
    from unittest.mock import Mock

    from django.core.management import call_command

    from library.management.commands import enrich_books
    from library.models import Book, Library

    library = Library.objects.create(name="Fixture")
    books = [
        Book.objects.create(library=library, title="Obra", isbn=isbn, authors=["Autora"])
        for isbn in ["9780261102217", "9788535914849"]
    ]
    settings.SANDBOX_MODE = True
    monkeypatch.setattr(enrich_books, "validate_sandbox_connection", lambda: None)
    sleep = Mock()
    monkeypatch.setattr(enrich_books.time, "sleep", sleep)
    hosts = []

    def limited(url, **kwargs):
        hosts.append(httpx.URL(url).host)
        return httpx.Response(429, headers={"Retry-After": "61"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(providers, "bounded_get", limited)
    path = tmp_path / "report.json"
    call_command(
        "enrich_books",
        library=library.pk,
        book_ids=",".join(str(book.pk) for book in books),
        delay=1,
        report_format="json",
        report_file=str(path),
        stdout=StringIO(),
    )
    run = json.loads(path.read_text())["run"]
    assert set(hosts) == {"openlibrary.org", "brasilapi.com.br"}
    assert run["state"] == "interrupted"
    assert run["stop_reason"] == "all_provider_hosts_suspended"
    assert run["started_book_ids"] == run["completed_book_ids"] == [books[0].pk]
    assert run["not_started_book_ids"] == [books[1].pk]
    assert run["search_completed_book_ids"] == []
    sleep.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("blocked", ["budget", "circuit"])
@pytest.mark.parametrize("query", ["Obra", "9780261102217"])
def test_search_endpoint_reports_all_providers_blocked(
    client, member, settings, monkeypatch, blocked, query
):
    from uuid import uuid4

    from library.enrichment_controls import EnrichmentControls
    from library.models import Library, Membership

    Membership.objects.create(library=Library.objects.create(name="Fixture"), user=member)
    hosts = ["openlibrary.org", "www.googleapis.com", "brasilapi.com.br"]
    if blocked == "budget":
        settings.ENRICHMENT_HTTP_DAILY_BUDGETS = dict.fromkeys(hosts, 0)
    else:
        store = EnrichmentControls()
        for host in hosts:
            nonce = uuid4()
            store.reserve_http(nonce, 1, host, paced=False)
            store.record_response(nonce, 1, host, 429, retry_after=30)
    monkeypatch.setattr(providers, "bounded_get", lambda *a, **kw: pytest.fail("HTTP sem reserva"))
    response = client.get("/api/v1/search", {"q": query})
    assert response.status_code == 400
    assert "indisponível" in response.json()["detail"]


@pytest.mark.django_db
def test_search_endpoint_keeps_partial_and_cached_results_with_exhausted_budgets(
    client, member, settings, monkeypatch
):
    from library.models import Library, Membership

    Membership.objects.create(library=Library.objects.create(name="Fixture"), user=member)
    settings.ENRICHMENT_HTTP_DAILY_BUDGETS = {"openlibrary.org": 1, "www.googleapis.com": 0}
    calls = []

    def respond(url, **kwargs):
        calls.append(httpx.URL(url).host)
        return httpx.Response(
            200,
            json={"docs": [{"key": "/works/OL1W", "title": "Obra parcial"}]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", respond)
    for _ in range(2):
        response = client.get("/api/v1/search", {"q": "Obra"})
        assert response.status_code == 200
        assert [book["title"] for book in response.json()] == ["Obra parcial"]
    assert calls == ["openlibrary.org"]


@pytest.mark.django_db
def test_denied_google_budget_does_not_count_key_as_used(settings, monkeypatch):
    settings.ENRICHMENT_HTTP_DAILY_BUDGETS = {"www.googleapis.com": 0}
    monkeypatch.setattr(providers, "bounded_get", lambda *a, **kw: pytest.fail("HTTP sem reserva"))
    lookup = providers.Lookup.shared()
    assert lookup.json("https://www.googleapis.com/books/v1/volumes", {"q": "Obra"}) == {}
    assert lookup.request_events[-1]["reason"] == "budget"
    assert not lookup.google_books_api_key_used
