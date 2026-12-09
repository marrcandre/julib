"""Read-only bibliographic enrichment service shared by API and commands."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Sequence, cast
from uuid import uuid4

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Field
from django.utils import timezone

from . import providers

ALLOWED_FIELDS = (
    "title",
    "subtitle",
    "authors",
    "publisher",
    "year",
    "language",
    "edition",
    "page_count",
    "description",
    "subjects",
    "cover_url",
)
IDENTITY_FIELDS = (
    "isbn",
    "title",
    "authors",
    "publisher",
    "edition",
    "year",
    "language",
    "source",
    "source_id",
)
EDITION_SALT = "julib.enrichment.edition"
EDITION_MAX_AGE = 15 * 60
PREVIEW_SALT = "julib.enrichment.preview.v1"
PREVIEW_MAX_AGE = 60 * 60
EDITION_PATH = re.compile(r"/books/OL[0-9]+M\Z")


@dataclass(frozen=True)
class EligibilityResult:
    eligible: tuple[str, ...]
    preserved: tuple[str, ...]
    ineligible: tuple[str, ...]


@dataclass(frozen=True)
class EditionCandidate:
    record_type: str
    source: str
    source_id: str
    attributes: dict[str, Any]
    edition_ref: str


@dataclass(frozen=True)
class PreviewResult:
    per_field: dict[str, dict[str, Any]]
    identity_hash: str


def _get(book: Any, field: str, default: Any = None) -> Any:
    if isinstance(book, dict):
        return book.get(field, default)
    return getattr(book, field, default)


def identity_payload(book: Any) -> dict[str, Any]:
    return {
        "book_id": _get(book, "id", _get(book, "pk")),
        "library_id": _get(book, "library_id"),
        **{field: canonical_field_value(field, _get(book, field, "")) for field in IDENTITY_FIELDS},
    }


def _canonical_text(value: str) -> str:
    return unicodedata.normalize("NFC", " ".join(value.split()))


def canonical_field_value(field: str, value: Any) -> Any:
    """Normalize a persisted field consistently for identity and receipt digests."""
    if field == "isbn":
        return providers.normalized_identifier(value)
    if field == "authors":
        if not isinstance(value, list):
            return []
        return [_canonical_text(item) if isinstance(item, str) else item for item in value]
    return _canonical_text(value) if isinstance(value, str) else value


def identity_hash(book: Any) -> str:
    serialized = json.dumps(
        identity_payload(book), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def value_hash(value: Any) -> str:
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def create_preview_token(
    book: Any,
    *,
    user_id: int,
    per_field: dict[str, dict[str, Any]],
) -> tuple[str, Any]:
    issued = timezone.now()
    expires = issued + timedelta(seconds=PREVIEW_MAX_AGE)
    fields = {
        field: {
            "candidate": item["candidate"],
            "provenance": item.get("provenance", {}),
            **(
                {"image_sha256": item["image_sha256"]}
                if isinstance(item.get("image_sha256"), str)
                else {}
            ),
        }
        for field, item in per_field.items()
        if field in ALLOWED_FIELDS and item.get("status") == "candidate"
    }
    claims = {
        "version": 1,
        "purpose": "book_enrichment_preview",
        "nonce": str(uuid4()),
        "issued_at": issued.isoformat(),
        "expires_at": expires.isoformat(),
        "user_id": int(user_id),
        "library_id": _get(book, "library_id"),
        "book_id": _get(book, "id", _get(book, "pk")),
        "identity": identity_payload(book),
        "identity_hash": identity_hash(book),
        "fields": fields,
    }
    token = signing.dumps(claims, salt=PREVIEW_SALT, compress=False)
    if len(token) > 128 * 1024:
        raise ValidationError("A prévia excede o tamanho máximo permitido.")
    return token, expires


def load_preview_token(
    token: str, *, user_id: int, library_id: int, book_id: int
) -> dict[str, Any]:
    if not isinstance(token, str) or len(token) > 128 * 1024:
        raise ValidationError("A prévia é grande demais ou inválida.")
    try:
        claims = signing.loads(token, salt=PREVIEW_SALT, max_age=PREVIEW_MAX_AGE)
    except signing.BadSignature as exc:
        raise ValidationError("A prévia expirou ou é inválida.") from exc
    if (
        claims.get("version") != 1
        or claims.get("purpose") != "book_enrichment_preview"
        or claims.get("user_id") != int(user_id)
        or claims.get("library_id") != int(library_id)
        or claims.get("book_id") != int(book_id)
        or not isinstance(claims.get("nonce"), str)
        or not isinstance(claims.get("fields"), dict)
    ):
        raise ValidationError("A prévia não corresponde a este usuário, biblioteca ou livro.")
    return claims


def _identity_matches(book: Any, claims: dict[str, Any], receipt: Any) -> bool:
    original = claims.get("identity")
    if not isinstance(original, dict):
        return False
    current = identity_payload(book)
    if current["book_id"] != claims.get("book_id") or current["library_id"] != claims.get(
        "library_id"
    ):
        return False
    applied = receipt.fields if receipt else {}
    for field in IDENTITY_FIELDS:
        previous = applied.get(field)
        if previous:
            if previous.get("state") != "applied" or value_hash(current[field]) != previous.get(
                "persisted_hash"
            ):
                return False
        elif current[field] != original.get(field):
            return False
    return True


def _receipt_matches_token(receipt: Any, candidates: dict[str, Any]) -> bool:
    if receipt is None:
        return True
    for field, previous in receipt.fields.items():
        claim = candidates.get(field)
        if not isinstance(claim, dict):
            return False
        if field == "cover_url":
            candidate_hash = value_hash(
                {"url": claim.get("candidate"), "sha256": claim.get("image_sha256")}
            )
        else:
            candidate_hash = value_hash(claim.get("candidate"))
        if candidate_hash != previous.get("candidate_hash"):
            return False
    return True


def _require_apply_authority(
    *, user_id: int, library: Any, pending_invite_id: int | None = None, lock: bool = False
) -> None:
    from django.contrib.auth import get_user_model

    from .invites import visible_memberships
    from .models import LibraryInvite, Membership

    users = get_user_model().objects.all()
    memberships = Membership.objects.all()
    invites = LibraryInvite.objects.all()
    if lock:
        users = users.select_for_update()
        memberships = memberships.select_for_update()
        invites = invites.select_for_update()
    user = users.filter(pk=user_id).first()
    if user is None or not user.is_active:
        raise PermissionDenied("Acesso à biblioteca revogado.")
    membership = memberships.filter(library=library, user_id=user_id).first()
    if membership is None:
        raise PermissionDenied("Acesso à biblioteca revogado.")
    pending = None
    if pending_invite_id is not None:
        pending = invites.filter(
            pk=pending_invite_id,
            library=library,
            accepted_at__isnull=True,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
    if not visible_memberships(user, pending).filter(pk=membership.pk).exists():
        raise PermissionDenied("Acesso à biblioteca revogado.")


def apply_preview(
    *,
    book_id: int,
    library: Any,
    user_id: int,
    preview_token: str,
    selected_fields: Sequence[str],
    lookup: Any | None = None,
    pending_invite_id: int | None = None,
) -> dict[str, Any]:
    from .enrichment_controls import lock_receipt, record_field
    from .models import Book

    selected = _normalize_requested(selected_fields)
    claims = load_preview_token(
        preview_token, user_id=user_id, library_id=library.pk, book_id=book_id
    )
    candidates = claims["fields"]
    if any(field not in candidates for field in selected):
        raise ValidationError("A seleção inclui um campo sem candidato assinado.")

    validated_cover = None
    cover_claim = candidates.get("cover_url")
    if "cover_url" in selected and isinstance(cover_claim, dict):
        _require_apply_authority(
            user_id=user_id, library=library, pending_invite_id=pending_invite_id
        )
        current_book = Book.objects.filter(pk=book_id, library=library).first()
        if current_book is None:
            raise ValidationError("Livro indisponível para aplicação.")
        existing_receipt = _existing_receipt(claims["nonce"])
        if not _receipt_matches_token(existing_receipt, candidates):
            raise ValidationError("O recibo não corresponde aos candidatos assinados.")
        if not _identity_matches(current_book, claims, existing_receipt):
            raise ValidationError("A identidade bibliográfica mudou; gere uma nova prévia.")
        previously_applied = existing_receipt.fields.get("cover_url") if existing_receipt else None
        if _is_missing(current_book, "cover_url") and not previously_applied:
            if lookup is None:
                raise ValidationError("A validação de capa não está disponível.")
            expected_digest = cover_claim.get("image_sha256")
            if not isinstance(expected_digest, str) or not re.fullmatch(
                "[a-f0-9]{64}", expected_digest
            ):
                raise ValidationError("A prévia não contém digest de capa válido.")
            validated_cover = lookup.image_candidate(
                cover_claim.get("candidate"), bypass_cache=True
            )

    with transaction.atomic():
        _require_apply_authority(
            user_id=user_id,
            library=library,
            pending_invite_id=pending_invite_id,
            lock=True,
        )
        book = Book.objects.select_for_update().get(pk=book_id, library=library)
        claims = load_preview_token(
            preview_token, user_id=user_id, library_id=library.pk, book_id=book.pk
        )
        try:
            expires_at = datetime.fromisoformat(claims["expires_at"])
            receipt = lock_receipt(claims["nonce"], user_id, library.pk, book.pk, expires_at)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError("A prévia expirou ou é inválida.") from exc
        if not _receipt_matches_token(receipt, candidates):
            raise ValidationError("O recibo não corresponde aos candidatos assinados.")
        if not _identity_matches(book, claims, receipt):
            raise ValidationError("A identidade bibliográfica mudou; gere uma nova prévia.")
        provenance = dict(book.provenance) if isinstance(book.provenance, dict) else {}
        applied_fields, preserved, conflicts = [], [], []
        cover_status = "not_selected"
        for field in selected:
            existing_field = receipt.fields.get(field)
            if existing_field:
                current_hash = value_hash(canonical_field_value(field, _get(book, field, "")))
                if (
                    existing_field["state"] == "removed_after_apply"
                    or current_hash != existing_field["persisted_hash"]
                ):
                    if existing_field["state"] != "removed_after_apply":
                        record_field(
                            receipt,
                            field,
                            existing_field["candidate_hash"],
                            existing_field["persisted_hash"],
                            "removed_after_apply",
                        )
                    if _is_missing(book, field):
                        conflicts.append(field)
                        if field == "cover_url":
                            cover_status = "failed"
                    else:
                        preserved.append(field)
                        if field == "cover_url":
                            cover_status = "preserved"
                    continue
            if field == "cover_url":
                if not _is_missing(book, field):
                    preserved.append(field)
                    cover_status = "preserved"
                    continue
                if (
                    validated_cover is None
                    or validated_cover.url != cover_claim.get("candidate")
                    or validated_cover.sha256 != cover_claim.get("image_sha256")
                ):
                    conflicts.append(field)
                    cover_status = "failed"
                    continue
            claim = candidates[field]
            value = claim.get("candidate") if isinstance(claim, dict) else None
            if providers.missing(value):
                conflicts.append(field)
                continue
            if not _is_missing(book, field):
                preserved.append(field)
                continue
            model_field = cast(Field, Book._meta.get_field(field))
            try:
                cleaned = model_field.clean(value, book)
            except (ValidationError, TypeError, ValueError):
                conflicts.append(field)
                continue
            origin = claim.get("provenance")
            if not isinstance(origin, dict) or not isinstance(origin.get("source"), str):
                conflicts.append(field)
                continue
            if field == "cover_url":
                assert validated_cover is not None
                origin = {**origin, "url": validated_cover.url}
                candidate_hash = value_hash(
                    {"url": validated_cover.url, "sha256": validated_cover.sha256}
                )
            else:
                candidate_hash = value_hash(value)
            setattr(book, field, cleaned)
            provenance[field] = origin
            record_field(
                receipt,
                field,
                candidate_hash,
                value_hash(canonical_field_value(field, cleaned)),
                "applied",
            )
            applied_fields.append(field)
            if field == "cover_url":
                cover_status = "applied"
        if applied_fields:
            book.provenance = provenance
            book.save(update_fields=[*applied_fields, "provenance"])
        receipt.state = (
            "partially_applied"
            if conflicts or preserved
            else "applied"
            if applied_fields
            else "reserved"
        )
        receipt.save(update_fields=["state"])
        return {
            "applied": applied_fields,
            "preserved": preserved,
            "conflicts": conflicts,
            "cover_status": cover_status,
            "book": book,
            "receipt": receipt,
        }


def _existing_receipt(nonce: str) -> Any | None:
    from .models import EnrichmentApplyReceipt

    return EnrichmentApplyReceipt.objects.filter(nonce=nonce).first()


def _is_missing(book: Any, field: str) -> bool:
    value = _get(book, field)
    if field == "cover_url" and _get(book, "cover_id"):
        return False
    if isinstance(value, str):
        return not value.strip()
    return providers.missing(value)


def _normalize_requested(fields: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(fields, (list, tuple)) or any(
        field not in ALLOWED_FIELDS for field in fields
    ):
        raise ValidationError("A seleção de campos é inválida.")
    return tuple(dict.fromkeys(fields))


class EnrichmentService:
    @staticmethod
    def _provider_candidates(
        base: dict[str, Any], lookup: Any, eligible: set[str]
    ) -> dict[str, Any]:
        options: dict[str, Any] = {"requested_fields": tuple(eligible)}
        if "cover_url" in eligible:
            options["validate_cover"] = False
        return providers.enrich_book(base, lookup, **options)

    @staticmethod
    def eligibility(book: Any, fields: Sequence[str]) -> EligibilityResult:
        requested = _normalize_requested(fields)
        eligible, preserved, ineligible = [], [], []
        for field in requested:
            if _is_missing(book, field):
                eligible.append(field)
            elif field == "cover_url" and _get(book, "cover_id"):
                ineligible.append(field)
            else:
                preserved.append(field)
        return EligibilityResult(tuple(eligible), tuple(preserved), tuple(ineligible))

    @staticmethod
    def _edition_attributes(record: dict[str, Any]) -> dict[str, Any]:
        attributes = {
            field: record.get(field)
            for field in ALLOWED_FIELDS
            if record.get(field) not in (None, "", [])
        } | {"isbn": providers.normalized_identifier(record.get("isbn"))}
        provenance = record.get("provenance")
        if isinstance(provenance, dict):
            attributes["provenance"] = {
                field: origin
                for field, origin in provenance.items()
                if field in ALLOWED_FIELDS and isinstance(origin, dict)
            }
        return attributes

    @staticmethod
    def _fetch_edition(lookup: Any, source_id: str) -> dict[str, Any]:
        if not isinstance(source_id, str) or not EDITION_PATH.fullmatch(source_id):
            raise ValidationError("A referência não aponta para uma edição válida.")
        data = lookup.json("https://openlibrary.org" + source_id + ".json", {})
        if data.get("key") != source_id:
            raise ValidationError("A edição bibliográfica mudou; gere uma nova prévia.")
        return providers.edition_data(data)

    @classmethod
    def discover_editions(
        cls,
        book: Any,
        *,
        lookup: Any,
        user_id: int,
    ) -> list[EditionCandidate]:
        if providers.normalized_identifier(_get(book, "isbn", "")):
            raise ValidationError("A descoberta de edição só é permitida sem ISBN válido.")
        title = str(_get(book, "title", "")).strip()
        authors = _get(book, "authors", [])
        author_text = (
            ", ".join(a for a in authors if isinstance(a, str)) if isinstance(authors, list) else ""
        )
        query = " ".join(part for part in (title, author_text) if part)[:200]
        if len(query) < 2:
            return []
        response = lookup.json(
            "https://openlibrary.org/search.json",
            {"q": query, "limit": 12, "lang": "pt", "fields": "key,title,author_name,editions"},
        )
        found: list[EditionCandidate] = []
        seen: set[str] = set()
        for work in providers.objects(response.get("docs")):
            editions = work.get("editions")
            docs = editions.get("docs") if isinstance(editions, dict) else []
            for item in providers.objects(docs):
                source_id = item.get("key")
                if (
                    not isinstance(source_id, str)
                    or not EDITION_PATH.fullmatch(source_id)
                    or source_id in seen
                ):
                    continue
                seen.add(source_id)
                try:
                    record = cls._fetch_edition(lookup, source_id)
                except ValidationError:
                    continue
                attrs = cls._edition_attributes(record)
                fingerprint = hashlib.sha256(
                    json.dumps(
                        attrs, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                    ).encode()
                ).hexdigest()
                claims = {
                    "version": 1,
                    "user_id": int(user_id),
                    "book_id": _get(book, "id", _get(book, "pk")),
                    "library_id": _get(book, "library_id"),
                    "identity_hash": identity_hash(book),
                    "source": "openlibrary",
                    "source_id": source_id,
                    "attributes_hash": fingerprint,
                    "candidate": attrs,
                }
                found.append(
                    EditionCandidate(
                        record_type="edition",
                        source="openlibrary",
                        source_id=source_id,
                        attributes=attrs,
                        edition_ref=signing.dumps(claims, salt=EDITION_SALT, compress=False),
                    )
                )
                if len(found) >= 12:
                    return found
        return found

    @classmethod
    def preview(
        cls,
        book: Any,
        fields: Sequence[str],
        *,
        lookup: Any,
        edition_ref: str | None = None,
        user_id: int | None = None,
    ) -> PreviewResult:
        requested = _normalize_requested(fields)
        eligible = set(cls.eligibility(book, requested).eligible)
        snapshot = {field: _get(book, field) for field in ALLOWED_FIELDS}
        candidate: dict[str, Any] = {}
        if edition_ref is not None and providers.normalized_identifier(_get(book, "isbn", "")):
            raise ValidationError("Livro com ISBN válido não aceita referência de edição.")
        if providers.normalized_identifier(_get(book, "isbn", "")):
            candidate = cls._provider_candidates(
                dict(snapshot, isbn=_get(book, "isbn")), lookup, eligible
            )
        else:
            if not edition_ref or user_id is None:
                raise ValidationError("Selecione uma edição antes da prévia.")
            if len(edition_ref) > 128 * 1024:
                raise ValidationError("A referência de edição é grande demais.")
            try:
                claims = signing.loads(edition_ref, salt=EDITION_SALT, max_age=EDITION_MAX_AGE)
            except signing.BadSignature as exc:
                raise ValidationError("A referência de edição expirou ou é inválida.") from exc
            if (
                claims.get("version") != 1
                or claims.get("user_id") != int(user_id)
                or claims.get("book_id") != _get(book, "id", _get(book, "pk"))
                or claims.get("library_id") != _get(book, "library_id")
                or claims.get("identity_hash") != identity_hash(book)
                or claims.get("source") != "openlibrary"
            ):
                raise ValidationError("A identidade do livro ou da edição mudou.")
            current = cls._fetch_edition(lookup, claims.get("source_id"))
            attrs = cls._edition_attributes(current)
            attrs["authors"] = claims["candidate"].get("authors", attrs.get("authors"))
            digest = hashlib.sha256(
                json.dumps(
                    attrs, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                ).encode()
            ).hexdigest()
            if digest != claims.get("attributes_hash"):
                raise ValidationError("Os atributos da edição mudaram; gere uma nova descoberta.")
            isbn = providers.normalized_identifier(claims["candidate"].get("isbn"))
            if isbn:
                candidate = cls._provider_candidates(dict(snapshot, isbn=isbn), lookup, eligible)
                candidate.pop("isbn", None)
            else:
                candidate = dict(claims["candidate"])
        per_field = {}
        validated_cover = None
        if "cover_url" in eligible and not providers.missing(candidate.get("cover_url")):
            validated_cover = lookup.image_candidate(candidate["cover_url"], bypass_cache=True)
            if validated_cover is not None:
                candidate["cover_url"] = validated_cover.url
                provenance = candidate.get("provenance")
                if isinstance(provenance, dict) and isinstance(provenance.get("cover_url"), dict):
                    provenance["cover_url"] = {
                        **provenance["cover_url"],
                        "url": validated_cover.url,
                    }
            else:
                candidate.pop("cover_url", None)
        for field in requested:
            if field not in eligible:
                per_field[field] = {"status": "preserved", "current": _get(book, field)}
                continue
            value = candidate.get(field)
            if field == "cover_url" and validated_cover is None:
                per_field[field] = {"status": "inconclusive", "current": snapshot[field]}
                continue
            if providers.missing(value):
                uncertain_outcomes = {
                    "provider_failure",
                    "http_429",
                    "consultation_suppressed",
                    "isbn_mismatch",
                    "invalid_value",
                }
                attempts = getattr(lookup, "field_provider_results", {}).get(field, [])
                uncertain = next(
                    (
                        str(attempt["outcome"])
                        for attempt in attempts
                        if attempt.get("outcome") in uncertain_outcomes
                    ),
                    None,
                )
                per_field[field] = {
                    "status": "inconclusive" if uncertain else "not_found",
                    "current": snapshot[field],
                    **({"reason": uncertain} if uncertain else {}),
                }
                continue
            per_field[field] = {
                "status": "candidate",
                "current": snapshot[field],
                "candidate": value,
                "provenance": candidate.get("provenance", {}).get(field, {}),
            }
            if field == "cover_url" and validated_cover is not None:
                per_field[field]["image_sha256"] = validated_cover.sha256
        return PreviewResult(per_field=per_field, identity_hash=identity_hash(book))
