from types import SimpleNamespace

import httpx
import pytest
from django.core.cache import cache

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


def _candidate(source: str, source_id: str, **fields):
    provenance = {
        field: {"source": source, "source_id": source_id}
        for field, value in fields.items()
        if value not in (None, "", [])
    }
    return {**fields, "source": source, "source_id": source_id, "provenance": provenance}


def test_enrich_book_limits_provider_resolution_to_requested_fields(monkeypatch):
    isbn = "9780261102217"
    calls = []

    def openlibrary(lookup, value):
        calls.append("openlibrary")
        return _candidate(
            "openlibrary", "/books/OL1M", publisher="Edition Press", title="Other title"
        )

    monkeypatch.setattr(providers, "openlibrary", openlibrary)
    monkeypatch.setattr(providers, "google", lambda *args: calls.append("google") or [])
    monkeypatch.setattr(providers, "brazil", lambda *args: calls.append("brazil") or {})

    result = providers.enrich_book(
        {"isbn": isbn}, lookup=SimpleNamespace(), requested_fields=("publisher",)
    )

    assert result["publisher"] == "Edition Press"
    assert result.get("title", "") == ""
    assert calls == ["openlibrary"]


def test_isbn_ranges_select_national_international_and_unknown_priorities():
    assert providers.classify_isbn("9786559882953") == "brazilian"
    assert providers.classify_isbn("9788535914849") == "brazilian"
    assert providers.classify_isbn("9780261102217") == "international"
    assert providers.classify_isbn("not-an-isbn") == "unknown"
    assert providers.provider_priority_for_isbn("9786559882953") == (
        "cbl",
        "openlibrary",
        "mercado-editorial",
        "google",
    )
    assert providers.provider_priority_for_isbn("9780261102217") == (
        "openlibrary",
        "google",
        "cbl",
        "mercado-editorial",
    )
    assert providers.provider_priority_for_isbn("not-an-isbn") == (
        "openlibrary",
        "google",
        "cbl",
        "mercado-editorial",
    )


def test_openlibrary_work_lookup_spaces_every_request_with_one_shared_limiter(monkeypatch):
    isbn = "9786700000007"
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    request_times = []
    cache.clear()

    def response(url, params, **kwargs):
        request_times.append(clock.now)
        request = httpx.Request("GET", url)
        if params.get("jscmd") == "data":
            payload = {f"ISBN:{isbn}": {"title": "Edição de teste", "authors": []}}
        elif params.get("jscmd") == "details":
            payload = {
                f"ISBN:{isbn}": {
                    "details": {
                        "title": "Edição de teste",
                        "isbn_13": [isbn],
                        "works": [{"key": "/works/OL987W"}],
                    }
                }
            }
        else:
            payload = {"description": "Descrição da obra."}
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(providers, "bounded_get", response)
    lookup = providers.Lookup(rate_limiter=limiter)

    result = providers.openlibrary(lookup, isbn)

    assert result["description"] == "Descrição da obra."
    assert request_times == [0.0, 1.0, 2.0]
    assert clock.sleeps == [1.0, 1.0]


def test_json_429_is_recorded_once_without_automatic_retry(monkeypatch):
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    calls = []

    def rate_limited(url, **kwargs):
        calls.append(url)
        return httpx.Response(
            429,
            headers={"Retry-After": "4"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", rate_limited)
    lookup = providers.Lookup(rate_limiter=limiter)

    assert lookup.json("https://openlibrary.org/api/books", {"q": "one"}) == {}

    assert len(calls) == 1
    assert lookup.request_metrics["openlibrary"]["http_429"] == 1
    assert lookup.provider_failures.get("openlibrary", 0) == 0
    assert limiter.events[0]["retry_after_seconds"] == 4.0


def test_image_429_is_recorded_by_the_same_limiter(monkeypatch):
    clock = FakeTime()
    limiter = HostRateLimiter(clock=clock.monotonic, sleep=clock.sleep, wall_clock=clock.wall)
    calls = []

    def rate_limited(url, **kwargs):
        calls.append(url)
        return httpx.Response(
            429,
            headers={"Retry-After": "2"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", rate_limited)
    lookup = providers.Lookup(rate_limiter=limiter)

    assert lookup.image("https://covers.openlibrary.org/b/id/987-M.jpg") == ""

    assert len(calls) == 1
    assert limiter.events[0]["host"] == "covers.openlibrary.org"


def test_non_brazilian_valid_isbn_uses_international_fallback_order(monkeypatch):
    isbn = "9786700000007"
    assert providers.normalized_identifier(isbn) == isbn
    assert providers.classify_isbn(isbn) == "international"
    calls = []
    monkeypatch.setattr(
        providers, "openlibrary", lambda lookup, value: calls.append("openlibrary") or {}
    )
    monkeypatch.setattr(
        providers, "google", lambda lookup, query, value: calls.append("google") or []
    )
    monkeypatch.setattr(
        providers,
        "brazil",
        lambda lookup, value, source: calls.append(source) or {},
    )
    result = providers.enrich_book({"isbn": isbn})
    assert calls == ["openlibrary", "google", "cbl", "mercado-editorial"]
    assert result["isbn"] == isbn
    assert not result.get("title")


def test_candidate_resolver_uses_national_priority_for_each_field_and_retains_origin():
    candidates = [
        _candidate("openlibrary", "/books/OL1M", description="Descrição internacional"),
        _candidate("google", "vol-1", subjects=["História"]),
        _candidate("cbl", "9788535914849", description="Sinopse CBL", subjects=["História"]),
    ]

    resolved = providers.resolve_candidates(
        candidates,
        "9788535914849",
        {"description", "subjects"},
    )

    assert resolved == {
        "description": ("Sinopse CBL", {"source": "cbl", "source_id": "9788535914849"}),
        "subjects": (["História"], {"source": "cbl", "source_id": "9788535914849"}),
    }


def test_candidate_resolver_skips_unknown_author_placeholder_and_uses_fallback():
    candidates = [
        _candidate("openlibrary", "/books/OL1M", authors=["Autoria desconhecida"]),
        _candidate("google", "vol-1", authors=["George Orwell"]),
    ]

    resolved = providers.resolve_candidates(
        candidates,
        "9780261102217",
        {"authors"},
    )

    assert resolved["authors"] == (
        ["George Orwell"],
        {"source": "google", "source_id": "vol-1"},
    )


def test_international_candidate_resolver_keeps_existing_provider_order():
    candidates = [
        _candidate("openlibrary", "/books/OL1M", description="Descrição OL", subjects=["OL"]),
        _candidate("google", "vol-1", description="Descrição Google", subjects=["Google"]),
    ]

    resolved = providers.resolve_candidates(
        candidates,
        "9780261102217",
        {"description", "subjects"},
    )

    assert resolved["description"][0] == "Descrição OL"
    assert resolved["subjects"][0] == ["OL"]


def test_candidate_resolver_falls_back_per_field_without_replacing_present_values():
    candidates = [
        _candidate("openlibrary", "/books/OL1M", subtitle="Subtítulo OL"),
        _candidate("google", "vol-1", description="Descrição Google"),
    ]

    resolved = providers.resolve_candidates(
        candidates,
        "9780261102217",
        {"subtitle", "description"},
    )

    assert resolved["subtitle"][0] == "Subtítulo OL"
    assert resolved["description"][0] == "Descrição Google"


def test_oversized_candidate_is_rejected_and_field_falls_back_to_next_source():
    candidates = [
        _candidate("cbl", "isbn", description="x" * 20_001),
        _candidate("mercado-editorial", "isbn", description="Descrição válida"),
    ]

    resolved = providers.resolve_candidates(candidates, "9788535914849", {"description"})

    assert resolved["description"][0] == "Descrição válida"
    assert resolved["description"][1]["source"] == "mercado-editorial"


def test_description_is_plain_text_and_over_limit_value_is_rejected():
    assert providers.plain_description("<p>Uma <b>descrição</b></p><p>Segunda</p>") == (
        "Uma descrição\n\nSegunda"
    )
    assert providers.plain_description("x" * 20_000) == "x" * 20_000
    assert providers.plain_description("x" * 20_001) == ""


def test_subjects_are_normalized_deduplicated_and_bounded():
    assert providers.normalize_subjects(["Literatura", "", "Literatura", "  História  "]) == [
        "Literatura",
        "História",
    ]
    assert providers.normalize_subjects(["x" * 201]) == []
    assert providers.normalize_subjects([str(i) for i in range(51)]) == []
    assert len(providers.normalize_subjects([str(i) for i in range(50)])) == 50
    assert providers.normalize_subjects(["x" * 200]) == ["x" * 200]
    assert providers.bounded_text("x" * 500, 500) == "x" * 500
    assert providers.bounded_text("x" * 501, 500) == ""


def test_brasilapi_maps_real_cbl_metadata_without_duplicate_subjects():
    class FakeLookup:
        def json(self, url, params):
            return {
                "isbn": "9788535914849",
                "provider": "cbl",
                "title": "1984",
                "subtitle": None,
                "synopsis": "Sinopse em português.",
                "subjects": ["Literatura", "Literatura", ""],
            }

    result = providers.brazil(FakeLookup(), "9788535914849", "cbl")

    assert result["description"] == "Sinopse em português."
    assert result["subjects"] == ["Literatura"]
    assert result["provenance"]["description"]["source"] == "cbl"


def test_google_maps_html_description_and_categories():
    class FakeLookup:
        def json(self, url, params):
            return {
                "items": [
                    {
                        "id": "vol-1",
                        "volumeInfo": {
                            "title": "1984",
                            "subtitle": "Edição anotada",
                            "description": "<p>Uma <b>distopia</b>.</p>",
                            "categories": ["Fiction", "Fiction", "Literature"],
                            "industryIdentifiers": [{"identifier": "9788535914849"}],
                        },
                    }
                ]
            }

    result = providers.google(FakeLookup(), "isbn:9788535914849", "9788535914849")[0]

    assert result["subtitle"] == "Edição anotada"
    assert result["description"] == "Uma distopia."
    assert result["subjects"] == ["Fiction", "Literature"]


def test_openlibrary_work_description_records_its_work_level_provenance():
    isbn = "9788535914849"

    class FakeLookup:
        def json(self, url, params):
            if params.get("jscmd") == "data":
                return {f"ISBN:{isbn}": {"title": "1984", "authors": [], "publishers": []}}
            if params.get("jscmd") == "details":
                return {
                    f"ISBN:{isbn}": {
                        "details": {
                            "key": "/books/OL1M",
                            "title": "1984",
                            "isbn_13": [isbn],
                            "works": [{"key": "/works/OL1W"}],
                        }
                    }
                }
            return {"description": {"value": "Descrição da obra."}}

    result = providers.openlibrary(FakeLookup(), isbn)

    assert result["description"] == "Descrição da obra."
    assert result["provenance"]["description"] == {
        "source": "openlibrary",
        "source_id": "/works/OL1W",
        "record_type": "work",
    }


def test_openlibrary_ignores_work_description_when_edition_isbn_mismatches():
    isbn = "9788535914849"
    work_calls = []

    class FakeLookup:
        def json(self, url, params):
            if params.get("jscmd") == "data":
                return {f"ISBN:{isbn}": {"title": "1984"}}
            if params.get("jscmd") == "details":
                return {
                    f"ISBN:{isbn}": {
                        "details": {
                            "title": "1984",
                            "isbn_13": ["9780261102217"],
                            "works": [{"key": "/works/OL1W"}],
                        }
                    }
                }
            work_calls.append(url)
            return {"description": "Descrição de outra edição."}

    result = providers.openlibrary(FakeLookup(), isbn)

    assert not result.get("description")
    assert work_calls == []


def test_enrichment_queries_each_needed_provider_once_and_stops_when_fields_resolve(monkeypatch):
    calls = []

    def fake_brazil(lookup, isbn, provider):
        calls.append(provider)
        values = (
            {"subtitle": "Subtítulo CBL", "subjects": ["História"]}
            if provider == "cbl"
            else {"description": "Sinopse Mercado"}
        )
        return providers.candidate(values, "brasilapi", isbn, origin=provider)

    monkeypatch.setattr(providers, "brazil", fake_brazil)
    monkeypatch.setattr(
        providers,
        "openlibrary",
        lambda lookup, isbn: calls.append("openlibrary") or {},
    )
    monkeypatch.setattr(
        providers,
        "google",
        lambda lookup, query, isbn: calls.append("google") or [],
    )

    class FakeLookup:
        def image(self, value):
            return value

    result = providers.enrich_book(
        {
            "isbn": "9788535914849",
            "title": "1984",
            "authors": ["George Orwell"],
            "publisher": "Companhia das Letras",
            "year": "2009",
            "language": "pt",
            "page_count": 416,
            "edition": "1ª ed.",
            "cover_url": "https://res.cloudinary.com/julib/manual.jpg",
            "cover_id": "julib/manual",
            "provenance": {
                "cover_url": {
                    "source": "manual",
                    "source_id": "",
                    "url": "https://res.cloudinary.com/julib/manual.jpg",
                }
            },
        },
        FakeLookup(),
    )

    assert calls == ["cbl", "openlibrary", "mercado-editorial"]
    assert result["subtitle"] == "Subtítulo CBL"
    assert result["description"] == "Sinopse Mercado"
    assert result["subjects"] == ["História"]
    assert result["provenance"]["subtitle"]["source"] == "cbl"
    assert result["provenance"]["description"]["source"] == "mercado-editorial"
    assert result["cover_url"] == "https://res.cloudinary.com/julib/manual.jpg"


def test_enrichment_uses_one_shared_isbn_priority_across_fields(monkeypatch):
    calls = []

    def fake_brazil(lookup, isbn, provider):
        calls.append(provider)
        value = "CBL" if provider == "cbl" else "Mercado"
        return providers.candidate(
            {"subtitle": value, "description": value, "subjects": [value]},
            "brasilapi",
            isbn,
            origin=provider,
        )

    monkeypatch.setattr(providers, "brazil", fake_brazil)
    monkeypatch.setattr(providers, "openlibrary", lambda lookup, isbn: {})
    monkeypatch.setattr(providers, "google", lambda lookup, query, isbn: [])

    class FakeLookup:
        def image(self, value):
            return value

    result = providers.enrich_book(
        {
            "isbn": "9788535914849",
            "title": "1984",
            "authors": ["George Orwell"],
            "publisher": "Companhia das Letras",
            "year": "2009",
            "language": "pt",
            "page_count": 416,
            "edition": "1ª ed.",
            "cover_url": "https://res.cloudinary.com/julib/manual.jpg",
            "cover_id": "julib/manual",
            "provenance": {"cover_url": {"source": "manual", "source_id": ""}},
        },
        FakeLookup(),
    )

    assert calls == ["cbl"]
    assert result["subtitle"] == "CBL"
    assert result["description"] == "CBL"


def test_field_attempt_report_contains_candidate_values_and_optimization(monkeypatch):
    isbn = "9788535914849"
    base = {
        "isbn": isbn,
        "title": "Título existente",
        "authors": ["Autoria existente"],
        "publisher": "",
        "year": "2020",
        "language": "pt",
        "page_count": 100,
        "edition": "1",
        "subtitle": "",
        "description": "",
        "subjects": ["Assunto existente"],
        "cover_url": "https://res.cloudinary.com/julib/manual.jpg",
        "cover_id": "julib/manual",
        "provenance": {"cover_url": {"source": "manual", "source_id": ""}},
    }

    def brazil(lookup, value, source):
        data = (
            {
                "description": "Descrição CBL",
                "title": "Título incidental da CBL",
                "subtitle": "x" * 600,
            }
            if source == "cbl"
            else {"publisher": "Editora", "description": "Descrição Mercado"}
        )
        return providers.candidate(data, "brasilapi", value, origin=source)

    monkeypatch.setattr(providers, "brazil", brazil)
    monkeypatch.setattr(providers, "openlibrary", lambda *args: {})
    monkeypatch.setattr(providers, "google", lambda *args: [])
    lookup = providers.Lookup()

    providers.enrich_book(base, lookup)

    description_attempts = lookup.field_provider_results["description"]
    cbl = next(item for item in description_attempts if item["provider"] == "cbl")
    mercado = next(item for item in description_attempts if item["provider"] == "mercado-editorial")
    assert cbl["candidate_value"] == "Descrição CBL"
    assert cbl["selected"] is True
    assert cbl["outcome"] == "candidate_valid"
    assert mercado["outcome"] == "optimization_skipped"
    assert mercado["consultation"] == "provider_called_for_other_fields"
    assert mercado["candidate_value"] == "Descrição Mercado"
    assert mercado["selected"] is False
    title_attempt = lookup.field_provider_results["title"][0]
    assert title_attempt["outcome"] == "optimization_skipped"
    assert title_attempt["reason"] == "field_already_present"
    assert title_attempt["candidate_value"] is None
    assert title_attempt["selected"] is False
    subtitle_attempt = next(
        item for item in lookup.field_provider_results["subtitle"] if item["provider"] == "cbl"
    )
    assert subtitle_attempt["outcome"] == "invalid_value"
    assert subtitle_attempt["candidate_validation"] == "invalid"


def test_sandbox_blocks_google_json_images_and_cached_redirects(settings, monkeypatch):
    settings.SANDBOX_MODE = True
    monkeypatch.setenv("GOOGLE_BOOKS_API_KEY", "present-but-unused")
    lookup = providers.Lookup()
    calls = []

    def cached(key):
        calls.append(key)
        return "https://books.google.com/books/content?id=cover"

    monkeypatch.setattr(providers.cache, "get", cached)
    monkeypatch.setattr(providers, "bounded_get", lambda *a, **kw: pytest.fail("Google no sandbox"))
    assert lookup.json("https://www.googleapis.com/books/v1/volumes", {}) == {}
    for host in ("books.google.com", "storage.googleapis.com", "books.googleusercontent.com"):
        assert lookup.image(f"https://{host}/cover.jpg") == ""
    assert calls == []
    assert not lookup.google_books_api_key_used
    assert lookup.image("https://covers.openlibrary.org/b/id/42-M.jpg") == ""
    assert len(calls) == 1


def test_sandbox_suppresses_google_redirect_before_transport(monkeypatch):
    calls = []

    def redirect(url, **kwargs):
        calls.append(url)
        return httpx.Response(
            302,
            headers={"location": "https://books.google.com/cover"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", redirect)
    lookup = providers.Lookup(sandbox_mode=True)
    assert lookup.image("https://covers.openlibrary.org/b/id/42-M.jpg") == ""
    assert len(calls) == 1
    assert lookup.request_metrics["google"]["suppressed_requests"] == 1


def test_enrichment_can_return_raw_cover_for_the_strict_preview_validator(monkeypatch):
    monkeypatch.setattr(
        providers,
        "brazil",
        lambda lookup, isbn, source: (
            providers.candidate(
                {"cover_url": "https://covers.openlibrary.org/b/id/42-L.jpg"},
                "brasilapi",
                isbn,
                origin=source,
            )
            if source == "cbl"
            else {}
        ),
    )

    lookup = providers.Lookup()
    monkeypatch.setattr(
        lookup,
        "image",
        lambda *_: pytest.fail("new preview must not use the legacy image cache/fetch"),
    )

    result = providers.enrich_book(
        {
            "isbn": "9788535914849",
            "title": "Title",
            "authors": ["Author"],
            "publisher": "Publisher",
            "year": "2020",
            "language": "pt",
            "edition": "1",
            "page_count": 100,
            "subtitle": "Subtitle",
            "description": "Description",
            "subjects": ["Subject"],
        },
        lookup,
        requested_fields=("cover_url",),
        validate_cover=False,
    )

    assert result["cover_url"] == "https://covers.openlibrary.org/b/id/42-L.jpg"
