import csv
import json
import os
import stat
import subprocess
import time
import tomllib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Q

from library import providers
from library.metadata import (
    DESCRIPTION_MAX_LENGTH,
    SUBTITLE_MAX_LENGTH,
    normalize_subjects,
    validate_subjects,
)
from library.models import Book, Library
from library.providers import normalized_identifier
from library.sandbox import validate_sandbox_connection
from library.services import optional_page_count

FIELD_LABELS = {
    "title": "título",
    "authors": "autores",
    "publisher": "editora",
    "year": "ano",
    "language": "idioma",
    "page_count": "páginas",
    "edition": "edição",
    "cover_url": "capa",
    "subtitle": "subtítulo",
    "description": "descrição",
    "subjects": "assuntos",
}
ENRICHABLE_FIELDS = tuple(FIELD_LABELS)
FIELD_REPORT_STATUSES = (
    "existing_preserved",
    "candidate_valid",
    "not_found",
    "invalid_value",
    "isbn_mismatch",
    "provider_failure",
    "http_429",
    "consultation_suppressed",
    "inconclusive",
    "not_processed",
)
MISSING_FIELDS_QUERY = (
    Q(title="")
    | Q(authors=[])
    | Q(authors=["Autoria desconhecida"])
    | Q(publisher="")
    | Q(year="")
    | Q(language="")
    | Q(page_count__isnull=True)
    | Q(edition="")
    | Q(cover_url="", cover_id="")
    | Q(subtitle="")
    | Q(description="")
    | Q(subjects=[])
)


def missing_fields(book: Book) -> set[str]:
    missing = {
        field
        for field in (
            "title",
            "publisher",
            "year",
            "language",
            "edition",
            "subtitle",
            "description",
        )
        if not getattr(book, field).strip()
    }
    if not book.authors or book.authors == ["Autoria desconhecida"]:
        missing.add("authors")
    if book.page_count is None:
        missing.add("page_count")
    if not book.cover_url and not book.cover_id:
        missing.add("cover_url")
    if not book.subjects:
        missing.add("subjects")
    return missing


def usable_value(field: str, value: Any) -> Any:
    if field == "page_count":
        return optional_page_count(value)
    if field == "authors":
        if (
            isinstance(value, list)
            and value
            and value != ["Autoria desconhecida"]
            and all(isinstance(a, str) and a.strip() for a in value)
        ):
            return [author.strip() for author in value]
        return None
    if field == "subjects":
        try:
            validate_subjects(value)
        except ValidationError:
            return None
        normalized = normalize_subjects(value)
        return normalized or None
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    max_length = {
        "subtitle": SUBTITLE_MAX_LENGTH,
        "description": DESCRIPTION_MAX_LENGTH,
    }.get(field)
    if max_length and len(value) > max_length:
        return None
    if field == "cover_url" and not value.startswith("https://"):
        return None
    return value


def available_updates(
    book: Book, enriched: dict[str, Any], eligible_fields: set[str]
) -> dict[str, Any]:
    missing = missing_fields(book) & eligible_fields
    return {
        field: value
        for field in ENRICHABLE_FIELDS
        if field in missing
        if (value := usable_value(field, enriched.get(field))) is not None
    }


def save_missing_fields(
    book_id: int, library: Library, enriched: dict[str, Any], eligible_fields: set[str]
) -> list[str]:
    with transaction.atomic():
        try:
            book = Book.objects.select_for_update().get(pk=book_id, library=library)
        except Book.DoesNotExist:
            return []
        updates = available_updates(book, enriched, eligible_fields)
        if not updates:
            return []
        provenance = dict(book.provenance) if isinstance(book.provenance, dict) else {}
        sources = enriched.get("provenance")
        if isinstance(sources, dict):
            for field in updates:
                origin = sources.get(field)
                if isinstance(origin, dict) and isinstance(origin.get("source"), str):
                    provenance[field] = origin
        for field, value in updates.items():
            setattr(book, field, value)
        book.provenance = provenance
        book.save(update_fields=[*updates, "provenance"])
        return list(updates)


def candidate_data(book: Book) -> dict[str, Any]:
    return {
        field: getattr(book, field)
        for field in (
            "title",
            "authors",
            "isbn",
            "publisher",
            "year",
            "language",
            "page_count",
            "edition",
            "subtitle",
            "description",
            "subjects",
            "cover_url",
            "cover_id",
            "source",
            "source_id",
            "provenance",
        )
    }


def select_books(
    library: Library, limit: int, book_ids: list[int] | None = None
) -> tuple[list[Book], int]:
    books = []
    skipped = 0
    queryset = (
        Book.objects.filter(library=library)
        .filter(MISSING_FIELDS_QUERY)
        .only(
            "pk",
            "title",
            "authors",
            "isbn",
            "publisher",
            "year",
            "language",
            "page_count",
            "edition",
            "subtitle",
            "description",
            "subjects",
            "cover_url",
            "cover_id",
            "source",
            "source_id",
            "provenance",
        )
        .order_by("pk")
    )
    if book_ids is not None:
        if not book_ids or len(book_ids) > limit or len(book_ids) != len(set(book_ids)):
            raise CommandError("--book-ids deve conter IDs únicos e respeitar --limit.")
        selected = list(queryset.filter(pk__in=book_ids))
        if len(selected) != len(book_ids):
            raise CommandError("Todos os IDs devem pertencer à biblioteca e estar elegíveis.")
        if any(not normalized_identifier(book.isbn) for book in selected):
            raise CommandError("Todos os livros selecionados precisam ter ISBN válido.")
        return selected, 0
    for book in queryset.iterator(chunk_size=200):
        if not normalized_identifier(book.isbn):
            skipped += 1
            continue
        books.append(book)
        if len(books) == limit:
            break
    return books, skipped


def csv_cell(value: Any) -> str | int:
    if isinstance(value, list):
        rendered = json.dumps(value, ensure_ascii=False)
    elif value is None:
        rendered = ""
    elif isinstance(value, int):
        return value
    else:
        rendered = str(value)
    if rendered.lstrip("\ufeff \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + rendered
    return rendered


class Command(BaseCommand):
    help = "Preenche campos bibliográficos ausentes sem substituir dados existentes."

    def add_arguments(self, parser):
        parser.add_argument("--library", type=int, required=True)
        parser.add_argument("--limit", type=int, default=5000)
        parser.add_argument("--delay", type=float, default=1.1)
        parser.add_argument("--host-delay", type=float, default=1.0)
        parser.add_argument("--host-429-cooldown", type=float, default=30.0)
        parser.add_argument(
            "--book-ids",
            default="",
            help="Lista opcional de IDs separados por vírgula para reproduzir uma amostra.",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Grava os campos ausentes; sem esta opção, apenas mostra uma prévia.",
        )
        parser.add_argument(
            "--report-format",
            choices=("csv", "json"),
            help="Formato do relatório detalhado opcional.",
        )
        parser.add_argument("--report-file", help="Caminho do arquivo de relatório detalhado.")

    def handle(self, *args, **options):
        sandbox = bool(getattr(settings, "SANDBOX_MODE", False))
        if options["limit"] < 1:
            raise CommandError("--limit deve ser maior que zero.")
        if options["delay"] < 0:
            raise CommandError("--delay não pode ser negativo.")
        if options["host_delay"] < 1:
            raise CommandError("--host-delay deve ser pelo menos 1 segundo.")
        if options["host_429_cooldown"] < options["host_delay"]:
            raise CommandError("--host-429-cooldown deve ser >= --host-delay.")
        book_ids = None
        if options["book_ids"]:
            try:
                book_ids = [int(value) for value in options["book_ids"].split(",")]
            except ValueError:
                raise CommandError(
                    "--book-ids deve conter somente inteiros separados por vírgula."
                ) from None
        if sandbox and options["apply"]:
            raise CommandError("No sandbox somente prévia é permitida; --apply foi bloqueado.")
        if bool(options.get("report_format")) != bool(options.get("report_file")):
            raise CommandError("--report-format e --report-file devem ser informados juntos.")
        if sandbox:
            if options.get("report_format") != "json" or not options.get("report_file"):
                raise CommandError("Sandbox exige relatório JSON privado para cada prévia.")
            report_path = Path(options["report_file"]).resolve()
            repository_root = Path(__file__).resolve().parents[4]
            if report_path == repository_root or repository_root in report_path.parents:
                raise CommandError("O relatório sandbox deve ficar fora do repositório.")
            try:
                parent_mode = stat.S_IMODE(report_path.parent.stat().st_mode)
            except OSError:
                raise CommandError(
                    "A pasta privada do relatório sandbox precisa existir."
                ) from None
            if parent_mode & 0o077:
                raise CommandError("A pasta de relatórios sandbox precisa ter permissões 0700.")
            validate_sandbox_connection()
        started_monotonic = time.monotonic()
        started_at = datetime.now(UTC).isoformat()
        if sandbox:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION READ ONLY")
                library = Library.objects.get(pk=options["library"])
                books, skipped = select_books(library, options["limit"], book_ids)
        else:
            try:
                library = Library.objects.get(pk=options["library"])
            except Library.DoesNotExist:
                raise CommandError("Biblioteca não encontrada.") from None
            books, skipped = select_books(library, options["limit"], book_ids)
        mode = "Aplicação" if options["apply"] else "Prévia"
        if not sandbox:
            self.stdout.write(
                f"{mode}: {len(books)} livros válidos para consulta nesta biblioteca."
            )
        filled = no_match = field_count = 0
        matched_books = 0
        mismatch_count = 0
        field_stats = {
            field: {"found": 0, "filled": 0, "preserved": 0} for field in ENRICHABLE_FIELDS
        }
        provider_stats: dict[str, dict[str, Any]] = {}
        book_provider_reports: dict[str, dict[str, Any]] = {}
        started_ids: list[int] = []
        completed_ids: list[int] = []
        interrupted_ids: list[int] = []
        not_started_ids: list[int] = []
        inconclusive_ids: list[int] = []
        books_with_candidates: set[int] = set()
        google_key_used = False
        fields_by_status = {
            field: {status: 0 for status in FIELD_REPORT_STATUSES} for field in ENRICHABLE_FIELDS
        }
        report_details: list[dict[str, Any]] = []
        selected_ids = [book.pk for book in books]
        processed_ids: list[int] = []
        shared_limiter = (
            providers.HostRateLimiter(
                min_interval=options["host_delay"],
                fallback_429_cooldown=options["host_429_cooldown"],
            )
            if sandbox
            else None
        )

        def provider_stat(name: str) -> dict[str, Any]:
            return provider_stats.setdefault(
                name,
                {
                    "_book_ids": set(),
                    "queried": 0,
                    "effective_http_requests": 0,
                    "successful_responses": 0,
                    "no_results": 0,
                    "field_queries_skipped_optimization": 0,
                    "matches": 0,
                    "failures": 0,
                    "isbn_mismatches": 0,
                    "technical_failures": 0,
                    "deadline_exhaustions": 0,
                    "http_429": 0,
                    "suppressed_requests": 0,
                    "wait_seconds": 0.0,
                    "suspension_reasons": {},
                },
            )

        def record_field_status(field: str, state: str) -> None:
            fields_by_status[field][state] += 1

        def source_for(enriched: dict[str, Any], field: str) -> str:
            origins = enriched.get("provenance")
            origin = origins.get(field) if isinstance(origins, dict) else None
            return str(origin.get("source") or "") if isinstance(origin, dict) else ""

        def display_value(field: str, value: Any) -> str:
            if field == "description" and isinstance(value, str) and len(value) > 160:
                return value[:160] + "… [prévia resumida]"
            if isinstance(value, list):
                return ", ".join(str(item) for item in value)
            return str(value)

        for index, book in enumerate(books, 1):
            if (
                sandbox
                and shared_limiter
                and providers.all_provider_hosts_suspended(shared_limiter)
            ):
                not_started_ids.extend(book.pk for book in books[index - 1 :])
                break
            started_ids.append(book.pk)
            eligible_fields = missing_fields(book)
            lookup = providers.Lookup(rate_limiter=shared_limiter, sandbox_mode=sandbox)
            enriched = providers.enrich_book(candidate_data(book), lookup)
            processed_ids.append(book.pk)
            completed_ids.append(book.pk)
            if normalized_identifier(enriched.get("isbn")) != book.isbn:
                enriched = {**enriched, "_isbn_mismatch": True}
            updates = (
                available_updates(book, enriched, eligible_fields)
                if not enriched.get("_isbn_mismatch")
                else {}
            )
            found_fields = {
                field: source_for(enriched, field)
                for field in eligible_fields
                if not enriched.get("_isbn_mismatch")
                if source_for(enriched, field)
                and usable_value(field, enriched.get(field)) is not None
            }
            if updates:
                matched_books += 1
                books_with_candidates.add(book.pk)
            matched_sources = set(found_fields.values())
            queried = set(getattr(lookup, "providers_queried", []))
            outcomes = dict(getattr(lookup, "provider_outcomes", {}))
            failures = getattr(lookup, "provider_failures", {})
            mismatches = set(getattr(lookup, "isbn_mismatches", set()))
            provider_attempts = list(getattr(lookup, "provider_attempts", []))
            field_provider_results = getattr(lookup, "field_provider_results", {})
            request_metrics = getattr(lookup, "request_metrics", {})
            request_events = getattr(lookup, "request_events", [])
            request_sequence = getattr(lookup, "request_sequence", [])
            google_key_used = google_key_used or bool(
                getattr(lookup, "google_books_api_key_used", False)
            )
            for source in queried:
                stats = provider_stat(source)
                stats["_book_ids"].add(book.pk)
                stats["queried"] += 1
                if not provider_attempts and outcomes.get(source) == "match":
                    stats["matches"] += 1
                stats["failures"] += failures.get(source, int(outcomes.get(source) == "failure"))
            if enriched.get("_isbn_mismatch"):
                mismatch_count += 1
            for attempt in provider_attempts:
                source = str(attempt["provider"])
                stats = provider_stat(source)
                stats["_book_ids"].add(book.pk)
                attempt_outcome = attempt["outcome"]
                if attempt_outcome in {"match", "match_with_provider_failure"}:
                    stats["matches"] += 1
                elif (
                    attempt_outcome == "no_result" or attempt_outcome == "cache_or_no_http_request"
                ):
                    stats["no_results"] += 1
                elif attempt_outcome == "isbn_mismatch":
                    stats["isbn_mismatches"] += 1
            for source, metrics in request_metrics.items():
                stats = provider_stat(source)
                stats["_book_ids"].add(book.pk)
                for metric_name in (
                    "http_requests",
                    "successful_responses",
                    "technical_failures",
                    "deadline_exhaustions",
                    "http_429",
                    "suppressed_requests",
                    "wait_seconds",
                ):
                    target_name = (
                        "effective_http_requests" if metric_name == "http_requests" else metric_name
                    )
                    stats[target_name] += metrics.get(metric_name, 0)

            for field_attempts in field_provider_results.values():
                for field_attempt in field_attempts:
                    if field_attempt.get("outcome") == "optimization_skipped":
                        provider_stat(str(field_attempt["provider"]))[
                            "field_queries_skipped_optimization"
                        ] += 1

            for source in providers.PROVIDER_NAMES:
                provider_stat(source)
            host_suspensions = shared_limiter.suspension_reasons if shared_limiter else {}
            for source, host in providers.PROVIDER_API_HOSTS.items():
                reason = host_suspensions.get(host)
                if reason:
                    provider_stat(source)["suspension_reasons"][host] = reason

            called_providers = list(getattr(lookup, "provider_call_sequence", []))
            book_provider_reports[str(book.pk)] = {
                "isbn_classification": getattr(
                    lookup, "isbn_classification", providers.classify_isbn(book.isbn)
                ),
                "effective_priority": list(
                    getattr(
                        lookup,
                        "effective_priority",
                        providers.provider_priority_for_isbn(book.isbn),
                    )
                ),
                "provider_call_sequence": called_providers,
                "actual_http_request_sequence": request_sequence,
                "provider_attempts": provider_attempts,
                "http_requests": request_events,
            }

            book_inconclusive = False
            for field in ENRICHABLE_FIELDS:
                if field in updates:
                    field_stats[field]["found"] += 1
                if field in updates:
                    field_count += 1
                elif (
                    field not in eligible_fields
                    and usable_value(field, getattr(book, field)) is not None
                ):
                    field_stats[field]["preserved"] += 1
            persisted: list[str] = []
            if not updates:
                no_match += 1
                state = (
                    "divergência de ISBN; preservado"
                    if enriched.get("_isbn_mismatch")
                    else "sem novos dados seguros"
                )
                if not sandbox:
                    self.stdout.write(f"{index}/{len(books)}: {book.title} — {state}.")
            elif options["apply"]:
                persisted = save_missing_fields(book.pk, library, enriched, eligible_fields)
                if persisted:
                    filled += 1
                    for field in persisted:
                        field_stats[field]["filled"] += 1
                    labels = ", ".join(FIELD_LABELS[field] for field in persisted)
                    status = f"preenchidos: {labels}"
                else:
                    status = "campos alterados durante a consulta; preservados"
            else:
                labels = ", ".join(FIELD_LABELS[field] for field in updates)
                status = f"preencheria: {labels}"
            if updates:
                details = "; ".join(
                    f"{FIELD_LABELS[field]} ({source_for(enriched, field)}): {display_value(field, value)}"
                    for field, value in updates.items()
                )
                if not sandbox:
                    self.stdout.write(
                        f"{index}/{len(books)}: {book.title} — {status}. Valores: {details}."
                    )
            if found_fields:
                found = ", ".join(
                    f"{FIELD_LABELS[field]} ({source})" for field, source in found_fields.items()
                )
                if not sandbox:
                    self.stdout.write(f"  Encontrados: {found}.")
            for field in ENRICHABLE_FIELDS:
                existing = field not in eligible_fields
                candidate = field in updates
                provider = source_for(enriched, field) if candidate else ""
                if sandbox:
                    field_attempts = list(field_provider_results.get(field, []))
                    attempt_outcomes = {attempt["outcome"] for attempt in field_attempts}
                    if existing:
                        field_status = "existing_preserved"
                        value = getattr(book, field)
                        origin = (
                            (book.provenance or {}).get(field, {})
                            if isinstance(book.provenance, dict)
                            else {}
                        )
                        provider = (
                            str(origin.get("source") or "") if isinstance(origin, dict) else ""
                        )
                    elif candidate:
                        field_status = "candidate_valid"
                        value = updates[field]
                    else:
                        value = None
                        if enriched.get("_isbn_mismatch") or "isbn_mismatch" in attempt_outcomes:
                            field_status = "isbn_mismatch"
                        elif "http_429" in attempt_outcomes:
                            field_status = "http_429"
                        elif "consultation_suppressed" in attempt_outcomes:
                            field_status = "consultation_suppressed"
                        elif "provider_failure" in attempt_outcomes:
                            field_status = "provider_failure"
                        elif "invalid_value" in attempt_outcomes:
                            field_status = "invalid_value"
                        elif not field_attempts or "not_consulted" in attempt_outcomes:
                            field_status = "inconclusive"
                        else:
                            field_status = "not_found"
                    record_field_status(field, field_status)
                    if field_status in {
                        "invalid_value",
                        "isbn_mismatch",
                        "provider_failure",
                        "http_429",
                        "consultation_suppressed",
                        "inconclusive",
                    }:
                        book_inconclusive = True
                    detail_row = {
                        "book_id": book.pk,
                        "isbn": book.isbn,
                        "isbn_classification": providers.classify_isbn(book.isbn),
                        "title": book.title,
                        "field": field,
                        "status": field_status,
                        "legacy_status": (
                            "já preenchido"
                            if field_status == "existing_preserved"
                            else "seria preenchido"
                            if field_status == "candidate_valid"
                            else "não encontrado"
                            if field_status == "not_found"
                            else "erro"
                        ),
                        "value": value,
                        "provider": provider,
                        "existing_value": getattr(book, field) if existing else None,
                        "candidate_value": updates.get(field),
                        "selected_provider": provider if candidate else "",
                        "effective_priority": list(providers.provider_priority_for_isbn(book.isbn)),
                        "qualitative_review": "not_performed",
                        "provider_attempts": field_attempts,
                        "rejection_reason": (
                            "divergência de ISBN"
                            if field_status == "isbn_mismatch"
                            else "resposta HTTP 429"
                            if field_status == "http_429"
                            else "consulta suprimida pelo circuit breaker"
                            if field_status == "consultation_suppressed"
                            else "falha técnica de provedor"
                            if field_status == "provider_failure"
                            else "valor inválido ou acima do limite"
                            if field_status == "invalid_value"
                            else "busca incompleta"
                            if field_status == "inconclusive"
                            else "provedores consultados sem resultado válido"
                            if field_status == "not_found"
                            else None
                        ),
                    }
                else:
                    value = None
                    if existing:
                        status = "já preenchido"
                        value = getattr(book, field)
                        origin = (
                            (book.provenance or {}).get(field, {})
                            if isinstance(book.provenance, dict)
                            else {}
                        )
                        provider = (
                            str(origin.get("source") or "") if isinstance(origin, dict) else ""
                        )
                    elif candidate and not options["apply"]:
                        status = "seria preenchido"
                        value = updates[field]
                    elif candidate and field in persisted:
                        status = "preenchido"
                        value = updates[field]
                    elif candidate:
                        status = "erro"
                        provider = source_for(enriched, field)
                    elif (
                        enriched.get("_isbn_mismatch") or failures or "failure" in outcomes.values()
                    ):
                        status = "erro"
                        error_providers = sorted(
                            mismatches
                            or failures
                            or {name for name, outcome in outcomes.items() if outcome == "failure"}
                        )
                        provider = ", ".join(error_providers)
                    else:
                        status = "não encontrado"
                    detail_row = {
                        "book_id": book.pk,
                        "isbn": book.isbn,
                        "title": book.title,
                        "field": field,
                        "status": status,
                        "value": value,
                        "provider": provider,
                    }
                report_details.append(detail_row)
            if sandbox and book_inconclusive:
                inconclusive_ids.append(book.pk)
            preserved = [
                FIELD_LABELS[field]
                for field in ENRICHABLE_FIELDS
                if field not in eligible_fields
                and usable_value(field, getattr(book, field)) is not None
            ]
            if preserved and not sandbox:
                self.stdout.write(f"  Preservados: {', '.join(preserved)}.")
            if queried and not sandbox:
                provider_line = ", ".join(
                    f"{source}={outcomes.get(source, 'correspondência' if source in matched_sources else 'consultado')}"
                    for source in sorted(queried)
                )
                self.stdout.write(f"  Provedores: {provider_line}.")
            if mismatches and not sandbox:
                self.stdout.write(f"  ISBN divergente em: {', '.join(sorted(mismatches))}.")
            if failures and not sandbox:
                self.stdout.write(
                    "  Falhas de consulta: "
                    + ", ".join(f"{source} ({count})" for source, count in sorted(failures.items()))
                    + "."
                )
            if shared_limiter and providers.all_provider_hosts_suspended(shared_limiter):
                not_started_ids.extend(item.pk for item in books[index:])
                break
            if options["delay"] > 0 and index < len(books):
                time.sleep(options["delay"])

        if sandbox and not_started_ids:
            for book in books:
                if book.pk not in not_started_ids:
                    continue
                for field in ENRICHABLE_FIELDS:
                    existing = field not in missing_fields(book)
                    field_status = "existing_preserved" if existing else "not_processed"
                    record_field_status(field, field_status)
                    report_details.append(
                        {
                            "book_id": book.pk,
                            "isbn": book.isbn,
                            "isbn_classification": providers.classify_isbn(book.isbn),
                            "title": book.title,
                            "field": field,
                            "status": field_status,
                            "legacy_status": "já preenchido" if existing else "não processado",
                            "value": getattr(book, field) if existing else None,
                            "provider": "",
                            "existing_value": getattr(book, field) if existing else None,
                            "candidate_value": None,
                            "selected_provider": "",
                            "effective_priority": list(
                                providers.provider_priority_for_isbn(book.isbn)
                            ),
                            "qualitative_review": "not_performed",
                            "provider_attempts": [],
                            "rejection_reason": "provedores indisponíveis"
                            if not existing
                            else None,
                        }
                    )

        if options["apply"]:
            summary = (
                f"Aplicação concluída: {filled} livros atualizados ({sum(item['filled'] for item in field_stats.values())} campos); "
                f"{no_match} sem preenchimento; {skipped} livros ignorados por ISBN inválido ou ausente."
            )
        else:
            if not sandbox:
                self.stdout.write(
                    f"Prévia concluída: {field_count} campos disponíveis; {no_match} sem resultado seguro; "
                    f"{skipped} livros ignorados por ISBN inválido ou ausente. Use --apply para gravar."
                )
            summary = ""
        if summary:
            self.stdout.write(summary)
        inconclusive_id_set = set(inconclusive_ids)
        search_completed_ids = [
            book_id for book_id in completed_ids if book_id not in inconclusive_id_set
        ]
        report_summary: dict[str, Any] = {
            "books_analyzed": len(completed_ids),
            "books_selected": len(selected_ids),
            "books_started": len(started_ids),
            "books_completed": len(completed_ids),
            "books_processing_completed": len(completed_ids),
            "books_search_completed": len(search_completed_ids),
            "books_interrupted": len(interrupted_ids),
            "books_not_started": len(not_started_ids),
            "books_not_processed": len(interrupted_ids) + len(not_started_ids),
            "books_with_new_metadata": matched_books,
            "books_without_new_metadata": max(0, len(processed_ids) - matched_books),
            "books_with_inconclusive_results": len(inconclusive_ids),
            "books_without_new_metadata_after_completed_search": sum(
                book_id not in books_with_candidates for book_id in search_completed_ids
            ),
            "invalid_isbn_skipped": skipped,
            "isbn_mismatch_books": mismatch_count,
            "fields_found": {field: values["found"] for field, values in field_stats.items()},
            "fields_filled": {field: values["filled"] for field, values in field_stats.items()},
            "fields_preserved": {
                field: values["preserved"] for field, values in field_stats.items()
            },
            "providers": {
                name: {
                    **{key: value for key, value in metrics.items() if key != "_book_ids"},
                    "books_consulted": len(metrics["_book_ids"]),
                }
                for name, metrics in provider_stats.items()
            },
        }
        if not options["apply"]:
            report_summary["fields_would_fill"] = report_summary["fields_found"]
        if sandbox:
            fields_by_provider: dict[str, dict[str, int]] = {}
            for item in report_details:
                field = item["field"]
                if item["candidate_value"] is not None:
                    source = item["selected_provider"] or "unknown"
                    fields_by_provider.setdefault(field, {}).setdefault(source, 0)
                    fields_by_provider[field][source] += 1
            report_summary["fields_by_status"] = fields_by_status
            report_summary["fields_by_provider"] = fields_by_provider
            report_summary["fields_by_provider"]["description"] = fields_by_provider.get(
                "description", {}
            )
        if options.get("report_file"):
            report: dict[str, Any] = {
                "mode": "apply" if options["apply"] else "preview",
                "summary": report_summary,
                "details": report_details,
            }
            if sandbox:
                assert shared_limiter is not None
                stop_reason = (
                    "all_provider_hosts_suspended"
                    if providers.all_provider_hosts_suspended(shared_limiter)
                    else None
                )
                try:
                    commit = subprocess.check_output(
                        ["git", "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
                    ).strip()
                except (OSError, subprocess.CalledProcessError):
                    commit = "unknown"
                report.update(
                    {
                        "report_schema_version": 3,
                        "rate_limits": shared_limiter.events,
                        "run": {
                            "id": str(uuid.uuid4()),
                            "started_at": started_at,
                            "duration_seconds": round(time.monotonic() - started_monotonic, 3),
                            "commit": commit,
                            "version": self._julib_version(),
                            "parameters": {
                                "library": options["library"],
                                "limit": options["limit"],
                                "delay": options["delay"],
                                "host_delay": options["host_delay"],
                                "host_429_cooldown": options["host_429_cooldown"],
                                "book_ids_replay": book_ids is not None,
                                "mode": "preview",
                            },
                            "provider_priority_policy": providers.provider_priority_policy(),
                            "selected_book_ids": selected_ids,
                            "processed_book_ids": completed_ids,
                            "started_book_ids": started_ids,
                            "completed_book_ids": completed_ids,
                            "interrupted_book_ids": interrupted_ids,
                            "not_started_book_ids": not_started_ids,
                            "inconclusive_book_ids": inconclusive_ids,
                            "search_completed_book_ids": search_completed_ids,
                            "isbn_classification_by_book": {
                                book_id: detail["isbn_classification"]
                                for book_id, detail in book_provider_reports.items()
                            },
                            "effective_priority_by_book": {
                                book_id: detail["effective_priority"]
                                for book_id, detail in book_provider_reports.items()
                            },
                            "provider_call_sequence_by_book": {
                                book_id: detail["provider_call_sequence"]
                                for book_id, detail in book_provider_reports.items()
                            },
                            "actual_http_request_sequence_by_book": {
                                book_id: detail["actual_http_request_sequence"]
                                for book_id, detail in book_provider_reports.items()
                            },
                            "book_diagnostics": book_provider_reports,
                            "google_books_api_key_configured": bool(
                                os.environ.get("GOOGLE_BOOKS_API_KEY")
                            ),
                            "google_books_api_key_used": google_key_used,
                            "worktree_dirty": bool(
                                subprocess.run(
                                    ["git", "status", "--porcelain"],
                                    text=True,
                                    capture_output=True,
                                    check=False,
                                ).stdout.strip()
                            ),
                            "worktree_changed_path_count": len(
                                subprocess.run(
                                    ["git", "status", "--porcelain"],
                                    text=True,
                                    capture_output=True,
                                    check=False,
                                ).stdout.splitlines()
                            ),
                            "state": "interrupted" if stop_reason else "completed",
                            "stop_reason": stop_reason,
                        },
                    }
                )
            try:
                descriptor = os.open(
                    options["report_file"],
                    os.O_WRONLY | os.O_CREAT | (os.O_EXCL if sandbox else os.O_TRUNC),
                    0o600,
                )
                os.chmod(options["report_file"], 0o600)
                with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as report_file:
                    if options["report_format"] == "json":
                        json.dump(report, report_file, ensure_ascii=False, indent=2)
                        report_file.write("\n")
                    else:
                        writer = csv.DictWriter(
                            report_file,
                            fieldnames=(
                                "record_type",
                                "mode",
                                "book_id",
                                "isbn",
                                "title",
                                "field",
                                "status",
                                "value",
                                "provider",
                                "existing_value",
                                "candidate_value",
                                "selected_provider",
                                "rejection_reason",
                                "summary",
                            ),
                        )
                        writer.writeheader()
                        writer.writerow(
                            {
                                "record_type": "summary",
                                "mode": report["mode"],
                                "summary": json.dumps(
                                    report_summary, ensure_ascii=False, sort_keys=True
                                ),
                            }
                        )
                        writer.writerows(
                            {
                                "record_type": "detail",
                                "mode": report["mode"],
                                **row,
                                "book_id": csv_cell(row["book_id"]),
                                "isbn": csv_cell(row["isbn"]),
                                "title": csv_cell(row["title"]),
                                "value": csv_cell(row["value"]),
                                "provider": csv_cell(row["provider"]),
                            }
                            for row in report_details
                        )
            except OSError as exc:
                raise CommandError(f"Não foi possível gravar o relatório: {exc}") from None
        if sandbox:
            assert shared_limiter is not None
            self.stdout.write(
                f"Sandbox: prévia concluída ({len(completed_ids)}/{len(selected_ids)} livros; "
                f"{field_count} campos candidatos; estado={'interrompido' if providers.all_provider_hosts_suspended(shared_limiter) else 'concluído'})."
            )
            if options.get("report_file"):
                self.stdout.write(f"Relatório: {Path(options['report_file']).resolve()}")
            self.stdout.write(
                "Resumo: " + json.dumps(report_summary, ensure_ascii=False, sort_keys=True)
            )
            return
        self.stdout.write(
            f"Resumo ({mode.lower()}): {len(books)} analisados; {matched_books} com novos metadados; "
            f"{max(0, len(books) - matched_books)} sem novos dados; "
            f"{sum(item['filled'] for item in field_stats.values())} campos gravados."
        )
        self.stdout.write(
            "JSON: "
            + json.dumps(
                {
                    **report_summary,
                    "mode": "apply" if options["apply"] else "preview",
                    "books_with_match": matched_books,
                    "books_without_fill": no_match,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )

    @staticmethod
    def _julib_version() -> str:
        project_file = Path(__file__).resolve().parents[3] / "pyproject.toml"
        with project_file.open("rb") as project:
            return str(tomllib.load(project)["project"]["version"])
