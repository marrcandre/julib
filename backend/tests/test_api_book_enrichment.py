import hashlib
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied

pytestmark = pytest.mark.django_db(transaction=True)


def _book_and_library(member):
    from library.models import Book, Library, Membership

    library = Library.objects.create(name="Casa de teste")
    Membership.objects.create(user=member, library=library, role=Membership.ROLE_ADMIN)
    book = Book.objects.create(
        library=library,
        title="Título preservado",
        authors=["Autora"],
        isbn="9780306406157",
        source="manual",
    )
    return book, library


def test_provider_limit_report_includes_429_without_error_body_or_url():
    from library.api import _enrichment_provider_limits, _enrichment_response

    lookup = SimpleNamespace(
        request_events=[
            {
                "provider": "openlibrary",
                "host": "openlibrary.org",
                "endpoint": "/books/OL1M.json",
                "outcome": "http_429",
                "retry_after_seconds": 22,
                "diagnostic": {"message": "private response"},
            }
        ]
    )
    result = _enrichment_provider_limits(lookup)

    assert result == [
        {
            "provider": "openlibrary",
            "host": "openlibrary.org",
            "state": "limited",
            "retry_after_seconds": 22,
        }
    ]
    response = _enrichment_response(lookup, {"ok": True, "provider_limits": result})
    assert response["Retry-After"] == "22"
    assert "private response" not in response.content.decode()


def test_provider_retry_after_fraction_is_rounded_up_for_http_header():
    from library.api import _enrichment_response

    lookup = SimpleNamespace(
        request_events=[
            {"outcome": "http_429", "retry_after_seconds": 1.25},
        ]
    )

    response = _enrichment_response(lookup, {"ok": True})

    assert response["Retry-After"] == "2"


def test_suppressed_provider_retry_after_is_exposed_to_client():
    from library.api import _enrichment_response

    lookup = SimpleNamespace(
        request_events=[
            {"outcome": "suppressed", "retry_after_seconds": 11},
        ]
    )

    response = _enrichment_response(lookup, {"ok": True})

    assert response["Retry-After"] == "11"


def test_preview_apply_is_idempotent_and_only_fills_selected_fields(client, member, monkeypatch):
    from library import providers
    from library.models import Book, EnrichmentApplyReceipt

    book, library = _book_and_library(member)

    class Lookup:
        request_events = [
            {
                "provider": "openlibrary",
                "host": "openlibrary.org",
                "outcome": "suppressed",
                "retry_after_seconds": 9,
                "url": "must-not-leak",
            }
        ]
        usage_summary = [{"provider": "openlibrary", "requests": 2}]

    monkeypatch.setattr(providers.Lookup, "shared", lambda **kwargs: Lookup())
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup, *, requested_fields: {
            **data,
            "publisher": "Editora candidata",
            "provenance": {"publisher": {"source": "openlibrary", "source_id": "OL1M"}},
        },
    )
    headers = {"HTTP_X_LIBRARY_ID": str(library.pk)}
    preview = client.post(
        f"/api/v1/books/{book.pk}/enrichment/preview",
        {"fields": ["publisher"]},
        content_type="application/json",
        **headers,
    )
    assert preview.status_code == 200
    assert preview.json()["per_field"]["publisher"]["candidate"] == "Editora candidata"
    assert preview.json()["provider_limits"] == [
        {
            "provider": "openlibrary",
            "host": "openlibrary.org",
            "state": "limited",
            "retry_after_seconds": 9,
        }
    ]
    assert preview.json()["usage_summary"] == [{"provider": "openlibrary", "requests": 2}]

    payload = {
        "preview_token": preview.json()["preview_token"],
        "selected_fields": ["publisher"],
    }
    applied = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        payload,
        content_type="application/json",
        **headers,
    )
    assert applied.status_code == 200
    assert applied.json()["applied"] == ["publisher"]
    book.refresh_from_db()
    assert book.publisher == "Editora candidata"
    assert book.title == "Título preservado"
    assert book.provenance["publisher"]["source"] == "openlibrary"
    assert EnrichmentApplyReceipt.objects.get().fields["publisher"]["state"] == "applied"

    repeated = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        payload,
        content_type="application/json",
        **headers,
    )
    assert repeated.status_code == 200
    assert repeated.json()["preserved"] == ["publisher"]
    assert Book.objects.get(pk=book.pk).publisher == "Editora candidata"


def test_apply_rejects_identity_change_and_revoked_membership(client, member, monkeypatch):
    from library import providers
    from library.models import Membership

    book, library = _book_and_library(member)

    class Lookup:
        request_events = []
        usage_summary = []

    monkeypatch.setattr(providers.Lookup, "shared", lambda **kwargs: Lookup())
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup, *, requested_fields: {
            **data,
            "publisher": "Editora candidata",
            "provenance": {"publisher": {"source": "openlibrary"}},
        },
    )
    headers = {"HTTP_X_LIBRARY_ID": str(library.pk)}
    preview = client.post(
        f"/api/v1/books/{book.pk}/enrichment/preview",
        {"fields": ["publisher"]},
        content_type="application/json",
        **headers,
    )
    token = preview.json()["preview_token"]

    book.title = "Identidade alterada"
    book.save(update_fields=["title"])
    response = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        {"preview_token": token, "selected_fields": ["publisher"]},
        content_type="application/json",
        **headers,
    )
    assert response.status_code == 400
    assert "identidade" in response.json()["detail"]

    book.title = "Título preservado"
    book.save(update_fields=["title"])
    from library.enrichment import apply_preview

    Membership.objects.filter(user=member, library=library).delete()
    with pytest.raises(PermissionDenied):
        apply_preview(
            book_id=book.pk,
            library=library,
            user_id=member.pk,
            preview_token=token,
            selected_fields=["publisher"],
        )
    denied = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        {"preview_token": token, "selected_fields": ["publisher"]},
        content_type="application/json",
        **headers,
    )
    assert denied.status_code == 403


def test_selected_isbn_free_edition_can_apply_signed_field_provenance(client, member, monkeypatch):
    from library import providers
    from library.models import Book, Library, Membership

    library = Library.objects.create(name="Casa de edição")
    Membership.objects.create(user=member, library=library, role=Membership.ROLE_ADMIN)
    book = Book.objects.create(
        library=library,
        title="Book title",
        authors=["Autoria desconhecida"],
        isbn="",
        source="manual",
    )
    edition = {
        "key": "/books/OL123M",
        "title": "Book title",
        "publishers": ["Edition Press"],
    }

    class Lookup:
        request_events = []
        usage_summary = []
        field_provider_results = {}

        def json(self, url, params=None):
            if url.endswith("/search.json"):
                return {
                    "docs": [
                        {
                            "title": "Book title",
                            "editions": {"docs": [{"key": "/books/OL123M"}]},
                        }
                    ]
                }
            return edition

    monkeypatch.setattr(providers.Lookup, "shared", lambda **kwargs: Lookup())
    headers = {"HTTP_X_LIBRARY_ID": str(library.pk)}
    discovery = client.post(
        f"/api/v1/books/{book.pk}/enrichment/editions",
        {},
        content_type="application/json",
        **headers,
    )
    assert discovery.status_code == 200
    edition_ref = discovery.json()["items"][0]["edition_ref"]
    preview = client.post(
        f"/api/v1/books/{book.pk}/enrichment/preview",
        {"fields": ["publisher"], "edition_ref": edition_ref},
        content_type="application/json",
        **headers,
    )
    assert preview.status_code == 200
    assert preview.json()["per_field"]["publisher"]["provenance"]["source"] == "openlibrary"

    applied = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        {
            "preview_token": preview.json()["preview_token"],
            "selected_fields": ["publisher"],
        },
        content_type="application/json",
        **headers,
    )

    assert applied.status_code == 200
    assert applied.json()["applied"] == ["publisher"]
    book.refresh_from_db()
    assert book.publisher == "Edition Press"
    assert book.provenance["publisher"]["source"] == "openlibrary"


@pytest.mark.parametrize("revoke_authority", ["deactivate_user", "detach_invite"])
def test_apply_rechecks_active_authority_after_cover_fetch(
    client, member, monkeypatch, revoke_authority
):
    from django.conf import settings
    from django.utils import timezone

    from library import providers
    from library.models import EnrichmentApplyReceipt, LibraryInvite, Membership

    book, library = _book_and_library(member)
    if revoke_authority == "detach_invite":
        monkeypatch.setattr(settings, "ALLOWED_EMAILS", [])
        invite = LibraryInvite.objects.create(
            library=library,
            created_by=member,
            token_hash="a" * 64,
            expires_at=timezone.now() + timedelta(days=1),
            accepted_at=timezone.now(),
            accepted_by=member,
        )
        Membership.objects.filter(library=library, user=member).update(invitation=invite)

    cover_url = "https://covers.openlibrary.org/b/id/1-M.jpg"
    digest = hashlib.sha256(b"validated-test-image").hexdigest()

    class Lookup:
        request_events = []
        usage_summary = []

        def __init__(self):
            self.image_calls = 0

        def image_candidate(self, url, *, bypass_cache):
            self.image_calls += 1
            assert bypass_cache is True
            if self.image_calls == 2:
                if revoke_authority == "deactivate_user":
                    member.__class__.objects.filter(pk=member.pk).update(is_active=False)
                else:
                    Membership.objects.filter(library=library, user=member).update(invitation=None)
            return SimpleNamespace(url=url, sha256=digest)

    lookup = Lookup()
    monkeypatch.setattr(providers.Lookup, "shared", lambda **kwargs: lookup)
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup, **kwargs: {
            **data,
            "cover_url": cover_url,
            "provenance": {"cover_url": {"source": "openlibrary", "source_id": "1"}},
        },
    )
    headers = {"HTTP_X_LIBRARY_ID": str(library.pk)}
    preview = client.post(
        f"/api/v1/books/{book.pk}/enrichment/preview",
        {"fields": ["cover_url"]},
        content_type="application/json",
        **headers,
    )
    assert preview.status_code == 200
    assert preview.json()["per_field"]["cover_url"]["status"] == "candidate"

    applied = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        {
            "preview_token": preview.json()["preview_token"],
            "selected_fields": ["cover_url"],
        },
        content_type="application/json",
        **headers,
    )

    assert applied.status_code == 403
    book.refresh_from_db()
    assert book.cover_url == ""
    assert not EnrichmentApplyReceipt.objects.exists()


def test_preview_returns_retry_after_when_operation_is_limited(client, member, monkeypatch):
    from library.enrichment_controls import ControlLimited, EnrichmentControls

    book, library = _book_and_library(member)

    def limited(*args, **kwargs):
        raise ControlLimited("budget", 37)

    monkeypatch.setattr(EnrichmentControls, "reserve_operation", limited)
    response = client.post(
        f"/api/v1/books/{book.pk}/enrichment/preview",
        {"fields": ["publisher"]},
        content_type="application/json",
        HTTP_X_LIBRARY_ID=str(library.pk),
    )
    assert response.status_code == 429
    assert response["Retry-After"] == "37"


def test_cover_failure_keeps_metadata_and_retry_reuses_signed_candidate(
    client, member, monkeypatch
):
    from types import SimpleNamespace

    from library import providers
    from library.models import EnrichmentApplyReceipt

    book, library = _book_and_library(member)
    provider_calls = []
    candidate_url = "https://covers.openlibrary.org/b/id/1-L.jpg"
    image_bytes = b"\xff\xd8\xff" + b"cover" * 30
    digest = hashlib.sha256(image_bytes).hexdigest()
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup, *, requested_fields, **kwargs: (
            provider_calls.append(tuple(requested_fields))
            or {
                **data,
                "publisher": "Editora candidata",
                "cover_url": candidate_url,
                "provenance": {
                    "publisher": {"source": "openlibrary"},
                    "cover_url": {"source": "openlibrary", "source_id": "1"},
                },
            }
        ),
    )

    class Lookup:
        request_events = []
        usage_summary = []

        def __init__(self, image):
            self.image = image
            self.image_calls = []

        def image_candidate(self, url, *, bypass_cache=True):
            from django.db import connection

            assert not connection.in_atomic_block
            self.image_calls.append(url)
            return self.image

    preview_lookup = Lookup(
        SimpleNamespace(url=candidate_url, sha256=digest, content_type="image/jpeg", size=153)
    )
    apply_lookup = Lookup(
        SimpleNamespace(url=candidate_url, sha256="b" * 64, content_type="image/jpeg", size=153)
    )
    retry_lookup = Lookup(
        SimpleNamespace(url=candidate_url, sha256=digest, content_type="image/jpeg", size=153)
    )
    lookups = iter([preview_lookup, apply_lookup, retry_lookup])
    monkeypatch.setattr(providers.Lookup, "shared", lambda **kwargs: next(lookups, retry_lookup))
    headers = {"HTTP_X_LIBRARY_ID": str(library.pk)}

    preview = client.post(
        f"/api/v1/books/{book.pk}/enrichment/preview",
        {"fields": ["publisher", "cover_url"]},
        content_type="application/json",
        **headers,
    )
    assert preview.status_code == 200
    assert preview.json()["per_field"]["cover_url"]["image_sha256"] == digest
    payload = {
        "preview_token": preview.json()["preview_token"],
        "selected_fields": ["publisher", "cover_url"],
    }

    partial = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        payload,
        content_type="application/json",
        **headers,
    )
    assert partial.status_code == 200
    assert partial.json()["applied"] == ["publisher"]
    assert partial.json()["conflicts"] == ["cover_url"]
    assert partial.json()["cover_status"] == "failed"
    book.refresh_from_db()
    assert book.publisher == "Editora candidata" and book.cover_url == ""

    retried = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        {**payload, "selected_fields": ["cover_url"]},
        content_type="application/json",
        **headers,
    )
    assert retried.status_code == 200
    assert retried.json()["applied"] == ["cover_url"]
    assert retried.json()["cover_status"] == "applied"
    book.refresh_from_db()
    assert book.cover_url == candidate_url
    assert book.cover_id == ""
    assert book.provenance["cover_url"]["url"] == candidate_url
    assert len(provider_calls) == 1
    assert preview_lookup.image_calls == [candidate_url]
    assert apply_lookup.image_calls == [candidate_url]
    assert retry_lookup.image_calls == [candidate_url]

    repeated = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        {**payload, "selected_fields": ["cover_url"]},
        content_type="application/json",
        **headers,
    )
    assert repeated.status_code == 200
    assert repeated.json()["preserved"] == ["cover_url"]
    assert retry_lookup.image_calls == [candidate_url]

    receipt = EnrichmentApplyReceipt.objects.get()
    receipt.fields["cover_url"]["candidate_hash"] = "b" * 64
    receipt.save(update_fields=["fields"])
    tampered_receipt = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        {**payload, "selected_fields": ["cover_url"]},
        content_type="application/json",
        **headers,
    )
    assert tampered_receipt.status_code == 400
    assert "recibo" in tampered_receipt.json()["detail"]


def test_manual_cover_added_after_preview_is_preserved_without_refetch(client, member, monkeypatch):
    from types import SimpleNamespace

    from library import providers
    from library.models import Book

    book, library = _book_and_library(member)
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup, *, requested_fields, **kwargs: {
            **data,
            "cover_url": "https://covers.openlibrary.org/b/id/1-L.jpg",
            "provenance": {"cover_url": {"source": "openlibrary"}},
        },
    )

    class PreviewLookup:
        request_events = []
        usage_summary = []

        def image_candidate(self, url, *, bypass_cache=True):
            return SimpleNamespace(
                url=url,
                sha256="a" * 64,
                content_type="image/jpeg",
                size=103,
            )

    class ApplyLookup:
        request_events = []
        usage_summary = []

        def image_candidate(self, *args, **kwargs):
            raise AssertionError("manual cover must prevent a refetch")

    lookups = iter([PreviewLookup(), ApplyLookup()])
    monkeypatch.setattr(providers.Lookup, "shared", lambda **kwargs: next(lookups))
    headers = {"HTTP_X_LIBRARY_ID": str(library.pk)}
    preview = client.post(
        f"/api/v1/books/{book.pk}/enrichment/preview",
        {"fields": ["cover_url"]},
        content_type="application/json",
        **headers,
    )
    assert preview.status_code == 200
    Book.objects.filter(pk=book.pk).update(
        cover_url="https://res.cloudinary.com/julib/manual.jpg", cover_id="julib/manual"
    )

    response = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        {
            "preview_token": preview.json()["preview_token"],
            "selected_fields": ["cover_url"],
        },
        content_type="application/json",
        **headers,
    )

    assert response.status_code == 200
    assert response.json()["preserved"] == ["cover_url"]
    assert response.json()["cover_status"] == "preserved"
    book.refresh_from_db()
    assert book.cover_id == "julib/manual"
    assert book.cover_url == "https://res.cloudinary.com/julib/manual.jpg"


def test_manual_upload_does_not_overwrite_a_cover_added_during_cloudinary_verification(
    client, member, monkeypatch
):
    from library import media
    from library.models import Book

    book, library = _book_and_library(member)
    winning = {
        "cover_id": f"julib/{library.pk}/winner",
        "cover_url": "https://res.cloudinary.com/julib/winner.jpg",
    }

    def verify_upload(lib, public_id):
        Book.objects.filter(pk=book.pk).update(**winning)
        return {
            "cover_id": f"julib/{library.pk}/loser",
            "cover_url": "https://res.cloudinary.com/julib/loser.jpg",
        }

    monkeypatch.setattr(media, "verify_upload", verify_upload)
    response = client.post(
        f"/api/v1/books/{book.pk}/cover",
        {"public_id": f"julib/{library.pk}/loser"},
        content_type="application/json",
        HTTP_X_LIBRARY_ID=str(library.pk),
    )

    assert response.status_code == 409
    book.refresh_from_db()
    assert book.cover_id == winning["cover_id"]
    assert book.cover_url == winning["cover_url"]


def test_cover_attachment_is_idempotent_and_skips_verification_for_a_different_cover(
    client, member, monkeypatch
):
    from library import media
    from library.models import Book

    book, library = _book_and_library(member)
    existing = {
        "cover_id": f"julib/{library.pk}/existing",
        "cover_url": "https://res.cloudinary.com/julib/existing.jpg",
    }
    Book.objects.filter(pk=book.pk).update(**existing)
    headers = {"HTTP_X_LIBRARY_ID": str(library.pk)}

    monkeypatch.setattr(
        media,
        "verify_upload",
        lambda *_: pytest.fail("different cover should be rejected before Cloudinary lookup"),
    )
    conflict = client.post(
        f"/api/v1/books/{book.pk}/cover",
        {"public_id": f"julib/{library.pk}/another"},
        content_type="application/json",
        **headers,
    )
    assert conflict.status_code == 409

    monkeypatch.setattr(media, "verify_upload", lambda *_: existing)
    repeated = client.post(
        f"/api/v1/books/{book.pk}/cover",
        {"public_id": existing["cover_id"]},
        content_type="application/json",
        **headers,
    )
    assert repeated.status_code == 200
    book.refresh_from_db()
    assert (book.cover_id, book.cover_url) == (existing["cover_id"], existing["cover_url"])


def test_cover_removed_after_apply_is_not_restored_by_replay(client, member, monkeypatch):
    from types import SimpleNamespace

    from library import providers
    from library.models import Book, EnrichmentApplyReceipt

    book, library = _book_and_library(member)
    cover_url = "https://covers.openlibrary.org/b/id/1-L.jpg"
    digest = "a" * 64

    class Lookup:
        request_events = []
        usage_summary = []

        def __init__(self, image):
            self.image = image
            self.calls = 0

        def image_candidate(self, url, *, bypass_cache=True):
            self.calls += 1
            if self.image is None:
                raise AssertionError("removed cover must not be fetched again")
            return self.image

    preview_lookup = Lookup(
        SimpleNamespace(url=cover_url, sha256=digest, content_type="image/jpeg", size=103)
    )
    apply_lookup = Lookup(
        SimpleNamespace(url=cover_url, sha256=digest, content_type="image/jpeg", size=103)
    )
    replay_lookup = Lookup(None)
    lookups = iter([preview_lookup, apply_lookup, replay_lookup])
    monkeypatch.setattr(providers.Lookup, "shared", lambda **kwargs: next(lookups))
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup, *, requested_fields, **kwargs: {
            **data,
            "cover_url": cover_url,
            "provenance": {"cover_url": {"source": "openlibrary"}},
        },
    )
    headers = {"HTTP_X_LIBRARY_ID": str(library.pk)}
    preview = client.post(
        f"/api/v1/books/{book.pk}/enrichment/preview",
        {"fields": ["cover_url"]},
        content_type="application/json",
        **headers,
    )
    token = preview.json()["preview_token"]
    payload = {"preview_token": token, "selected_fields": ["cover_url"]}
    applied = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        payload,
        content_type="application/json",
        **headers,
    )
    assert applied.status_code == 200
    Book.objects.filter(pk=book.pk).update(cover_url="")

    replay = client.post(
        f"/api/v1/books/{book.pk}/enrichment/apply",
        payload,
        content_type="application/json",
        **headers,
    )

    assert replay.status_code == 200
    assert replay.json()["conflicts"] == ["cover_url"]
    assert replay.json()["cover_status"] == "failed"
    assert Book.objects.get(pk=book.pk).cover_url == ""
    assert EnrichmentApplyReceipt.objects.get().fields["cover_url"]["state"] == (
        "removed_after_apply"
    )
    assert replay_lookup.calls == 0
