import httpx
import pytest

from library.providers import search_books


def response(url, data, status=200):
    return httpx.Response(status, json=data, request=httpx.Request("GET", url))


@pytest.mark.parametrize(
    "value",
    [
        "978\u00a00261102217",
        "978\t0261102217",
        "978\ufeff0261102217",
        "978\u00850261102217",
    ],
)
def test_backend_isbn_normalization_accepts_unicode_whitespace(value):
    from library.services import normalize_isbn

    assert normalize_isbn(value) == "9780261102217"


def test_backend_isbn_normalization_rejects_non_ascii_digits():
    from django.core.exceptions import ValidationError

    from library.services import normalize_isbn

    with pytest.raises(ValidationError):
        normalize_isbn("978026110221²")


@pytest.mark.parametrize(
    ("query", "isbn", "returned"),
    [
        ("9788570550156", "9788570550156", "8570550154"),
        ("isbn:9786583581112", "9786583581112", "9786583581112"),
        ("978-85-7055-015-6", "9788570550156", "8570550154"),
        ("\ufeff9788570550156", "9788570550156", "8570550154"),
        ("\u0085" + "9788570550156", "9788570550156", "8570550154"),
        ("\ufeffisbn:9788570550156", "9788570550156", "8570550154"),
        (
            "\u0085" + "isbn:" + "\ufeff" + "9788570550156",
            "9788570550156",
            "8570550154",
        ),
    ],
)
def test_brazilian_isbn_fallback_normalizes_and_matches(monkeypatch, query, isbn, returned):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs.get("params", {})))
        if "googleapis" in url:
            return response(url, {"items": []})
        if "openlibrary" in url:
            return response(url, {"docs": []})
        return response(
            url,
            {
                "isbn": returned,
                "title": "Título brasileiro",
                "authors": ["Autor"],
                "publisher": "Editora",
                "page_count": 656,
                "year": 2025,
                "provider": "cbl",
                "cover_url": None,
            },
        )

    monkeypatch.setattr("library.providers.bounded_get", get)
    books = search_books(query)
    assert len(books) == 1
    assert books[0]["isbn"] == isbn
    assert books[0]["title"] == "Título brasileiro"
    assert books[0]["source"] == "brasilapi"
    assert books[0]["page_count"] == 656
    assert any(
        url == "https://brasilapi.com.br/api/isbn/v1/" + isbn and params.get("providers") == "cbl"
        for url, params in calls
    )
    assert any(params.get("providers") == "mercado-editorial" for _, params in calls)
    assert calls[0][0].startswith("https://brasilapi.com.br/")
    assert next(i for i, (url, _) in enumerate(calls) if "googleapis" in url) > next(
        i for i, (url, _) in enumerate(calls) if url.startswith("https://openlibrary.org/api/books")
    )


def test_isbn_search_rejects_wrong_editions_and_preserves_text_search(monkeypatch):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        if "googleapis" in url:
            return response(
                url,
                {
                    "items": [
                        {
                            "id": "wrong",
                            "volumeInfo": {
                                "title": "Outra edição",
                                "authors": ["Autor"],
                                "industryIdentifiers": [
                                    {"type": "ISBN_13", "identifier": "9780261102217"}
                                ],
                            },
                        }
                    ]
                },
            )
        if "openlibrary" in url:
            return response(url, {"docs": []})
        return response(url, {"isbn": "9780261102217", "title": "Errado", "authors": ["Autor"]})

    monkeypatch.setattr("library.providers.bounded_get", get)
    assert search_books("9788570550156") == []
    calls.clear()
    assert search_books("Outra edição")[0]["title"] == "Outra edição"
    assert len(calls) == 2
    assert "openlibrary" in calls[0] and "googleapis" in calls[1]


def test_invalid_isbn_with_unicode_separators_is_rejected_without_providers(monkeypatch):
    from django.core.exceptions import ValidationError

    calls = []
    monkeypatch.setattr(
        "library.providers.bounded_get",
        lambda url, **kwargs: calls.append(url),
    )
    with pytest.raises(ValidationError, match="ISBN"):
        search_books("\ufeff9780261102218")
    assert calls == []


def test_missing_isbn_is_not_found_and_network_failure_is_honest(monkeypatch):
    from django.core.exceptions import ValidationError

    def get(url, **kwargs):
        if "googleapis" in url:
            return response(url, {"items": []})
        if "openlibrary" in url:
            return response(url, {"docs": []})
        return response(url, {}, 404)

    monkeypatch.setattr("library.providers.bounded_get", get)
    assert search_books("9788570550156") == []

    def fail(url, **kwargs):
        raise httpx.ReadTimeout("unavailable")

    monkeypatch.setattr("library.providers.bounded_get", fail)
    with pytest.raises(ValidationError):
        search_books("9788570550156")


@pytest.mark.django_db
def test_explicit_invalid_isbn_is_rejected_without_text_search(client, member, monkeypatch):
    from library.models import Library, Membership

    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return response(url, {"docs": []})

    monkeypatch.setattr("library.providers.bounded_get", get)
    library = Library.objects.create(name="Casa")
    Membership.objects.create(library=library, user=member)

    result = client.get(
        "/api/v1/search",
        {"q": "isbn:9780261102218"},
        HTTP_X_LIBRARY_ID=str(library.pk),
    )

    assert result.status_code in (400, 422)
    assert "ISBN" in result.json()["detail"]
    assert calls == []


@pytest.mark.django_db
def test_long_cover_provenance_does_not_break_typed_search_results(client, member, monkeypatch):
    from library.models import Library, Membership

    long_url = "https://books.google.com/books/content?id=long&extra=" + "x" * 1100
    candidates = [
        {
            "title": "Candidato válido",
            "authors": ["Autor"],
            "isbn": "",
            "source": "openlibrary",
            "source_id": "OL1M",
            "provenance": {},
        },
        {
            "title": "Candidato com URL extensa",
            "authors": ["Autor"],
            "isbn": "",
            "source": "google",
            "source_id": "long",
            "cover_url": long_url,
            "provenance": {
                "cover_url": {
                    "source": "google",
                    "source_id": "long",
                    "url": long_url,
                }
            },
        },
    ]
    monkeypatch.setattr("library.providers.search_books", lambda *args, **kwargs: candidates)
    library = Library.objects.create(name="Casa")
    Membership.objects.create(library=library, user=member)

    result = client.get(
        "/api/v1/search",
        {"q": "livro"},
        HTTP_X_LIBRARY_ID=str(library.pk),
    )

    assert result.status_code == 200
    items = result.json()
    assert [item["title"] for item in items] == [
        "Candidato válido",
        "Candidato com URL extensa",
    ]
    assert items[1]["cover_url"] == ""
    assert "cover_url" not in items[1]["provenance"]


def test_brasilapi_attribution_and_google_cover_provenance():
    from library.models import Book
    from library.presentation import cover_attribution

    book = Book(title="Livro", source="brasilapi", source_id="9788570550156")
    assert cover_attribution(book)["attribution_name"] == ""
    book.cover_url = "https://books.google.com/books/content?id=test&img=1"
    assert cover_attribution(book)["attribution_name"] == "Google Books"
