from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError

from library import media, services
from library.models import Book, Library, Membership, Tag
from library.presentation import book_data

pytestmark = pytest.mark.django_db


def registration(client, member, book):
    lib = Library.objects.create(name="Casa")
    Membership.objects.create(library=lib, user=member)
    response = client.post(
        "/api/v1/registrations",
        {"key": str(uuid4()), "book": book},
        content_type="application/json",
    )
    return response, lib


def test_registration_retains_sources_and_upload_replaces_only_cover_source(
    client, member, monkeypatch
):
    lib = Library.objects.create(name="Casa")
    Membership.objects.create(library=lib, user=member)
    book = services.create_book(
        lib,
        {
            "title": "Livro",
            "authors": ["Autor"],
            "publisher": "Editora",
            "source": "brasilapi",
            "source_id": "123",
            "cover_url": "https://books.google.com/books/content?id=cover",
            "provenance": {
                "publisher": {"source": "google", "source_id": "data"},
                "cover_url": {
                    "source": "google",
                    "source_id": "cover",
                    "url": "https://books.google.com/books/content?id=cover",
                },
            },
        },
    )
    assert Book.objects.get(pk=book.pk).provenance["publisher"]["source"] == "google"
    assert book_data(book)["metadata_attribution_name"] == "Google Books"
    monkeypatch.setattr(
        media,
        "verify_upload",
        lambda *args: {
            "cover_id": f"julib/{lib.pk}/own",
            "cover_url": "https://res.cloudinary.com/own.jpg",
        },
    )
    response = client.put(
        f"/api/v1/books/{book.pk}",
        {
            "title": "Livro",
            "authors": ["Autor"],
            "publisher": "Editora",
            "source": "brasilapi",
            "source_id": "123",
            "cover_public_id": f"julib/{lib.pk}/own",
        },
        content_type="application/json",
    )
    assert response.status_code == 200
    book.refresh_from_db()
    assert book.provenance["publisher"]["source"] == "google"
    assert book.provenance["cover_url"]["source"] == "manual"
    assert book_data(book)["attribution_name"] == ""


def test_registration_rejects_unknown_provenance_field(client, member):
    response, _ = registration(
        client,
        member,
        {
            "title": "Livro",
            "authors": ["Autor"],
            "provenance": {"isbn": {"source": "google"}},
        },
    )

    assert response.status_code != 200
    assert Book.objects.count() == 0


def test_registration_rejects_unknown_provenance_entry_shape(client, member):
    response, _ = registration(
        client,
        member,
        {
            "title": "Livro",
            "authors": ["Autor"],
            "provenance": {
                "title": {"source": "google", "confidence": 1.0},
            },
        },
    )

    assert response.status_code != 200
    assert Book.objects.count() == 0


def test_registration_rejects_provenance_for_empty_field(client, member):
    response, _ = registration(
        client,
        member,
        {
            "title": "Livro",
            "authors": ["Autor"],
            "publisher": "",
            "provenance": {"publisher": {"source": "google"}},
        },
    )

    assert response.status_code != 200
    assert Book.objects.count() == 0


def test_registration_rejects_misassigned_or_insecure_provenance_urls(client, member):
    response, _ = registration(
        client,
        member,
        {
            "title": "Livro",
            "authors": ["Autor"],
            "provenance": {
                "title": {
                    "source": "google",
                    "url": "https://books.google.com/books?id=1",
                },
            },
        },
    )

    assert response.status_code != 200
    assert Book.objects.count() == 0

    response, _ = registration(
        client,
        member,
        {
            "title": "Outro livro",
            "authors": ["Autor"],
            "cover_url": "https://covers.openlibrary.org/b/id/1-M.jpg",
            "provenance": {
                "cover_url": {
                    "source": "openlibrary",
                    "source_id": "1",
                    "url": "http://covers.openlibrary.org/b/id/1-M.jpg",
                },
            },
        },
    )

    assert response.status_code != 200
    assert Book.objects.count() == 0


@pytest.mark.parametrize(
    "malformed_url",
    [
        "https://[",
        "https://example.com:bad/cover.jpg",
        "https://exa mple.com/capa.jpg",
    ],
)
def test_registration_returns_validation_error_for_malformed_provenance_url(
    client, member, malformed_url
):
    client.raise_request_exception = False
    response, _ = registration(
        client,
        member,
        {
            "title": "Livro",
            "authors": ["Autor"],
            "cover_url": malformed_url,
            "provenance": {
                "cover_url": {
                    "source": "openlibrary",
                    "url": malformed_url,
                },
            },
        },
    )

    assert response.status_code in [400, 422]
    assert Book.objects.count() == 0


def test_book_provenance_validation_rejects_malformed_https_hostname():
    malformed_url = "https://exa mple.com/capa.jpg"

    with pytest.raises(DjangoValidationError):
        services.validate_book_provenance(
            {
                "cover_url": malformed_url,
                "provenance": {
                    "cover_url": {
                        "source": "openlibrary",
                        "url": malformed_url,
                    },
                },
            }
        )


def test_registration_rejects_unrecognized_provenance_source(client, member):
    response, _ = registration(
        client,
        member,
        {
            "title": "Livro",
            "authors": ["Autor"],
            "provenance": {"title": {"source": "unknown-provider"}},
        },
    )

    assert response.status_code != 200
    assert Book.objects.count() == 0


@pytest.mark.parametrize(
    "entry",
    [
        {"source": []},
        {"source": "google", "source_id": {}},
        {"source": "google", "alternatives": 42},
        {"source": "google", "record_type": "unknown"},
    ],
)
def test_create_book_rejects_malformed_provenance_entries_directly(member, entry):
    lib = Library.objects.create(name="Casa")

    with pytest.raises(DjangoValidationError, match="Origem de dados inválida"):
        services.create_book(
            lib,
            {
                "title": "Livro",
                "authors": ["Autor"],
                "publisher": "Editora",
                "provenance": {"publisher": entry},
            },
        )

    assert Book.objects.count() == 0


def test_registration_accepts_valid_field_provenance(client, member):
    response, _ = registration(
        client,
        member,
        {
            "title": "Livro",
            "authors": ["Autor"],
            "publisher": "Editora",
            "provenance": {"publisher": {"source": "google", "source_id": "volume"}},
        },
    )

    assert response.status_code == 200, response.content
    assert Book.objects.get(pk=response.json()["book_id"]).provenance["publisher"] == {
        "source": "google",
        "source_id": "volume",
        "url": "",
        "alternatives": [],
        "record_type": None,
    }


def test_registration_deduplicates_authors_and_keeps_subjects_separate_from_tags(client, member):
    lib = Library.objects.create(name="Casa")
    Membership.objects.create(library=lib, user=member)
    tag = Tag.objects.create(library=lib, name="Minha tag")
    response = client.post(
        "/api/v1/registrations",
        {
            "key": str(uuid4()),
            "book": {
                "title": "Livro",
                "authors": [
                    "  Ada   Lovelace ",
                    "ada lovelace",
                    " Grace Hopper ",
                    "Straße",
                    "STRASSE",
                ],
                "subjects": ["Computação", " computação ", "História"],
                "tag_ids": [tag.pk],
            },
        },
        content_type="application/json",
    )

    assert response.status_code == 200, response.content
    book = Book.objects.get(pk=response.json()["book_id"])
    assert book.authors == ["Ada Lovelace", "Grace Hopper", "Straße"]
    assert book.subjects == ["Computação", "História"]
    assert list(book.tags.values_list("name", flat=True)) == ["Minha tag"]


def test_old_registration_retry_with_new_empty_provenance_is_idempotent(client, member):
    lib = Library.objects.create(name="Casa")
    Membership.objects.create(library=lib, user=member)
    payload = {"key": str(uuid4()), "book": {"title": "Livro", "authors": ["Autor"]}}
    first = client.post("/api/v1/registrations", payload, content_type="application/json")
    assert first.status_code == 200
    payload["book"]["provenance"] = {}
    second = client.post("/api/v1/registrations", payload, content_type="application/json")
    assert second.json() == first.json() and Book.objects.count() == 1


def test_additive_migration_accepts_old_writer_without_provenance():
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader

    old_apps = (
        MigrationLoader(connection)
        .project_state([("library", "0007_book_is_desired_alter_importrow_copy_and_more")])
        .apps
    )
    lib = Library.objects.create(name="Casa")
    old_book = old_apps.get_model("library", "Book").objects.create(
        library_id=lib.pk, title="Old writer", authors=["Autor"]
    )
    assert Book.objects.get(pk=old_book.pk).provenance == {}
