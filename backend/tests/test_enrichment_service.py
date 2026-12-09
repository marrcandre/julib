from types import SimpleNamespace

import pytest
from django.core import signing


def test_eligibility_preserves_populated_fields_and_excludes_manual_cover():
    from library.enrichment import EnrichmentService

    book = SimpleNamespace(
        id=7,
        library_id=3,
        isbn="",
        title="Existing title",
        subtitle="",
        authors=["Autoria desconhecida"],
        publisher="",
        year="",
        language="",
        edition="",
        page_count=None,
        description="",
        subjects=[],
        cover_url="",
        cover_id="manual-asset",
        source="manual",
        source_id="",
        provenance={},
    )

    result = EnrichmentService.eligibility(book, ["title", "authors", "publisher", "cover_url"])

    assert result.eligible == ("authors", "publisher")
    assert result.preserved == ("title",)
    assert result.ineligible == ("cover_url",)


def test_edition_discovery_signs_only_verified_openlibrary_editions():
    from library.enrichment import EnrichmentService

    book = SimpleNamespace(
        id=7,
        library_id=3,
        isbn="",
        title="Book title",
        authors=["Author Name"],
        publisher="",
        edition="",
        year="",
        language="",
        source="manual",
        source_id="",
    )
    edition = {
        "key": "/books/OL123M",
        "title": "Book title",
        "publish_date": "2020",
        "isbn_13": ["9780306406157"],
        "authors": [{"key": "/authors/OL1A"}],
    }

    class Lookup:
        def json(self, url, params=None):
            if url.endswith("/search.json"):
                return {
                    "docs": [
                        {
                            "key": "/works/OL123W",
                            "title": "Book title",
                            "author_name": ["Author Name"],
                            "editions": {
                                "docs": [{"key": "/works/OL999W"}, {"key": "/books/OL123M"}]
                            },
                        }
                    ]
                }
            return edition

    result = EnrichmentService.discover_editions(book, lookup=Lookup(), user_id=11)

    assert len(result) == 1
    assert result[0].record_type == "edition"
    assert result[0].source_id == "/books/OL123M"
    claims = signing.loads(result[0].edition_ref, salt="julib.enrichment.edition")
    assert claims["user_id"] == 11
    assert claims["book_id"] == 7
    assert claims["candidate"]["isbn"] == "9780306406157"
    assert claims["candidate"]["authors"] == ["Autoria desconhecida"]
    assert book.isbn == ""


def test_edition_reference_rejects_identity_change_and_work_ids():
    from django.core.exceptions import ValidationError

    from library.enrichment import EnrichmentService

    book = SimpleNamespace(
        id=7,
        library_id=3,
        isbn="",
        title="Book title",
        authors=["Author Name"],
        publisher="",
        edition="",
        year="",
        language="",
        source="manual",
        source_id="",
        subtitle="",
        page_count=None,
        description="",
        subjects=[],
        cover_url="",
        cover_id="",
        provenance={},
    )
    edition = {"key": "/books/OL123M", "title": "Book title", "publish_date": "2020"}

    class Lookup:
        def json(self, url, params=None):
            if url.endswith("/search.json"):
                return {
                    "docs": [
                        {
                            "title": "Book title",
                            "author_name": ["Author Name"],
                            "editions": {"docs": [{"key": "/books/OL123M"}]},
                        }
                    ]
                }
            return edition

    lookup = Lookup()
    edition_ref = EnrichmentService.discover_editions(book, lookup=lookup, user_id=11)[
        0
    ].edition_ref
    book.title = "Changed later"
    with pytest.raises(ValidationError, match="identidade"):
        EnrichmentService.preview(
            book, ["publisher"], lookup=lookup, edition_ref=edition_ref, user_id=11
        )
    with pytest.raises(ValidationError, match="edição válida"):
        EnrichmentService._fetch_edition(lookup, "/works/OL123W")


def test_selected_edition_preview_keeps_field_provenance_for_apply():
    from library.enrichment import EnrichmentService

    book = SimpleNamespace(
        id=7,
        library_id=3,
        isbn="",
        title="Book title",
        authors=["Author Name"],
        subtitle="",
        publisher="",
        year="",
        language="",
        edition="",
        page_count=None,
        description="",
        subjects=[],
        cover_url="",
        cover_id="",
        source="manual",
        source_id="",
        provenance={},
    )
    edition = {
        "key": "/books/OL123M",
        "title": "Book title",
        "publishers": ["Edition Press"],
    }

    class Lookup:
        field_provider_results = {}

        def json(self, url, params=None):
            if url.endswith("/search.json"):
                return {
                    "docs": [
                        {"title": "Book title", "editions": {"docs": [{"key": "/books/OL123M"}]}}
                    ]
                }
            return edition

    lookup = Lookup()
    ref = EnrichmentService.discover_editions(book, lookup=lookup, user_id=11)[0].edition_ref
    result = EnrichmentService.preview(
        book, ["publisher"], lookup=lookup, edition_ref=ref, user_id=11
    )

    assert result.per_field["publisher"]["status"] == "candidate"
    assert result.per_field["publisher"]["provenance"]["source"] == "openlibrary"
    assert result.per_field["publisher"]["provenance"]["source_id"] == "/books/OL123M"


@pytest.mark.parametrize(
    "outcome",
    [
        "provider_failure",
        "http_429",
        "consultation_suppressed",
        "isbn_mismatch",
        "invalid_value",
    ],
)
def test_preview_marks_provider_uncertainty_as_inconclusive_not_not_found(monkeypatch, outcome):
    from library import providers
    from library.enrichment import EnrichmentService

    book = SimpleNamespace(
        id=5,
        library_id=2,
        isbn="9780306406157",
        title="Existing title",
        subtitle="",
        authors=["Author"],
        publisher="",
        year="",
        language="",
        edition="",
        page_count=None,
        description="",
        subjects=[],
        cover_url="",
        cover_id="",
        source="manual",
        source_id="",
        provenance={},
    )

    class Lookup:
        field_provider_results = {
            "publisher": [
                {
                    "provider": "openlibrary",
                    "outcome": outcome,
                    "reason": "provider_request_failed",
                }
            ]
        }

    monkeypatch.setattr(providers, "enrich_book", lambda data, lookup, **kwargs: data)
    result = EnrichmentService.preview(book, ["publisher"], lookup=Lookup())

    assert result.per_field["publisher"]["status"] == "inconclusive"
    assert result.per_field["publisher"]["reason"] == outcome


def test_requested_fields_are_closed_and_deduplicated():
    from django.core.exceptions import ValidationError

    from library.enrichment import EnrichmentService

    book = SimpleNamespace(title="Title", authors=[], publisher="")
    result = EnrichmentService.eligibility(book, ["authors", "publisher", "authors"])
    assert result.eligible == ("authors", "publisher")
    with pytest.raises(ValidationError):
        EnrichmentService.eligibility(book, ["isbn"])


def test_legacy_command_uses_service_eligibility_without_changing_field_scope():
    from library.management.commands.enrich_books import missing_fields

    book = SimpleNamespace(
        id=3,
        library_id=2,
        isbn="",
        title="Existing",
        subtitle="",
        authors=["Autoria desconhecida"],
        publisher="",
        year="",
        language="",
        edition="",
        page_count=None,
        description="",
        subjects=[],
        cover_url="",
        cover_id="manual-asset",
        source="manual",
        source_id="",
        provenance={},
    )
    assert missing_fields(book) == {
        "authors",
        "publisher",
        "year",
        "language",
        "edition",
        "subtitle",
        "page_count",
        "description",
        "subjects",
    }


def test_preview_uses_only_missing_requested_fields_and_never_returns_isbn(monkeypatch):
    from django.core.exceptions import ValidationError

    from library import providers
    from library.enrichment import EnrichmentService

    book = SimpleNamespace(
        id=5,
        library_id=2,
        isbn="9780306406157",
        title="Existing title",
        subtitle="",
        authors=["Author"],
        publisher="",
        year="",
        language="",
        edition="",
        page_count=None,
        description="",
        subjects=[],
        cover_url="",
        cover_id="",
        source="manual",
        source_id="",
        provenance={},
    )
    calls = []

    def enrich(base, lookup, *, requested_fields):
        calls.append(tuple(requested_fields))
        return {
            **base,
            "publisher": "Candidate Press",
            "provenance": {"publisher": {"source": "cbl", "source_id": "9780306406157"}},
        }

    monkeypatch.setattr(providers, "enrich_book", enrich)
    result = EnrichmentService.preview(book, ["title", "publisher"], lookup=object(), user_id=11)
    assert calls == [("publisher",)]
    assert result.per_field["title"]["status"] == "preserved"
    assert result.per_field["publisher"]["candidate"] == "Candidate Press"
    assert "isbn" not in result.per_field
    with pytest.raises(ValidationError, match="não aceita"):
        EnrichmentService.preview(
            book, ["publisher"], lookup=object(), edition_ref="irrelevant", user_id=11
        )


def test_persisted_value_hash_supports_non_identity_fields():
    from library.enrichment import canonical_field_value, value_hash

    assert canonical_field_value("description", "  texto\n  adicional ") == "texto adicional"
    assert value_hash(canonical_field_value("page_count", 120)) == value_hash(120)


def test_preview_validates_cover_bytes_without_using_the_legacy_image_cache(monkeypatch):
    from types import SimpleNamespace

    from library import providers
    from library.enrichment import EnrichmentService

    book = SimpleNamespace(
        id=5,
        library_id=2,
        isbn="9780306406157",
        title="Title",
        subtitle="",
        authors=["Author"],
        publisher="",
        year="",
        language="",
        edition="",
        page_count=None,
        description="",
        subjects=[],
        cover_url="",
        cover_id="",
        source="manual",
        source_id="",
        provenance={},
    )
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup, *, requested_fields, **kwargs: {
            **data,
            "cover_url": "https://covers.openlibrary.org/b/id/1-L.jpg",
            "provenance": {"cover_url": {"source": "openlibrary", "source_id": "1"}},
        },
    )

    class Lookup:
        def __init__(self):
            self.calls = []

        def image_candidate(self, url, *, bypass_cache=True):
            self.calls.append((url, bypass_cache))
            return SimpleNamespace(
                url="https://images.mercadoeditorial.org/cover.jpg",
                content_type="image/jpeg",
                sha256="a" * 64,
                size=103,
            )

    lookup = Lookup()
    result = EnrichmentService.preview(book, ["cover_url"], lookup=lookup, user_id=11)

    assert lookup.calls == [("https://covers.openlibrary.org/b/id/1-L.jpg", True)]
    assert result.per_field["cover_url"]["candidate"] == (
        "https://images.mercadoeditorial.org/cover.jpg"
    )
    assert result.per_field["cover_url"]["image_sha256"] == "a" * 64


def test_preview_drops_cover_candidate_when_byte_validation_fails(monkeypatch):
    from types import SimpleNamespace

    from library import providers
    from library.enrichment import EnrichmentService

    book = SimpleNamespace(
        id=5,
        library_id=2,
        isbn="9780306406157",
        title="Title",
        authors=["Author"],
        publisher="",
        edition="",
        year="",
        language="",
        source="manual",
        source_id="",
        cover_url="",
        cover_id="",
    )
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup, *, requested_fields, **kwargs: {
            **data,
            "cover_url": "https://covers.openlibrary.org/b/id/1-L.jpg",
            "provenance": {"cover_url": {"source": "openlibrary"}},
        },
    )

    class Lookup:
        def image_candidate(self, url, *, bypass_cache=True):
            return None

    result = EnrichmentService.preview(book, ["cover_url"], lookup=Lookup(), user_id=11)

    assert result.per_field["cover_url"]["status"] == "inconclusive"
    assert "candidate" not in result.per_field["cover_url"]


def test_preview_token_expiration_is_not_renewed_for_cover_retry(monkeypatch):
    from types import SimpleNamespace

    from django.core import signing
    from django.core.exceptions import ValidationError

    from library.enrichment import create_preview_token, load_preview_token

    book = SimpleNamespace(id=5, library_id=2, isbn="9780306406157", title="Title")
    old_timestamp = signing.b62_encode(int(signing.time.time()) - 3601)
    monkeypatch.setattr(signing.TimestampSigner, "timestamp", lambda self: old_timestamp)
    token, _ = create_preview_token(
        book,
        user_id=11,
        per_field={
            "cover_url": {
                "status": "candidate",
                "candidate": "https://covers.openlibrary.org/b/id/1-L.jpg",
                "image_sha256": "a" * 64,
                "provenance": {"source": "openlibrary"},
            }
        },
    )

    with pytest.raises(ValidationError, match="expirou"):
        load_preview_token(token, user_id=11, library_id=2, book_id=5)
