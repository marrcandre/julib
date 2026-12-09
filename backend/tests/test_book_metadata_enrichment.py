import csv
import json
from io import StringIO

import httpx
import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from library import services
from library.models import Book, Library

pytestmark = pytest.mark.django_db
ISBN = "9788535914849"


def make_book(library=None, **fields):
    return services.create_book(
        library or Library.objects.create(name="Casa"),
        {
            "title": "Livro",
            "authors": ["Autora"],
            "isbn": ISBN,
            "publisher": "Editora",
            "year": "2020",
            "language": "pt",
            "page_count": 200,
            "edition": "1ª edição",
            **fields,
        },
    )


def result(data, **values):
    provenance = {
        key: {"source": "cbl", "source_id": ISBN}
        for key, value in values.items()
        if value not in (None, "", [])
    }
    return {**data, **values, "provenance": provenance}


def test_metadata_enrichment_defaults_to_preview_with_values_and_sources(monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    book = make_book(library)
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: result(
            data,
            subtitle="Subtítulo",
            description="Uma sinopse extensa com texto seguro.",
            subjects=["História", "Literatura"],
        ),
    )
    output = StringIO()

    call_command("enrich_books", library=library.pk, delay=0, stdout=output)

    book.refresh_from_db()
    assert (book.subtitle, book.description, book.subjects) == ("", "", [])
    assert "subtítulo" in output.getvalue().lower()
    assert "cbl" in output.getvalue()
    assert "Uma sinopse extensa" in output.getvalue()
    assert "JSON:" in output.getvalue()


def test_apply_fills_only_empty_metadata_and_preserves_manual_provenance(monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    book = make_book(
        library,
        subtitle="Subtítulo manual",
        provenance={"subtitle": {"source": "manual", "source_id": ""}},
    )
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: result(
            data,
            subtitle="Subtítulo da API",
            description="Descrição da API",
            subjects=["História", " história ", "Literatura"],
        ),
    )

    call_command("enrich_books", library=library.pk, delay=0, apply=True, stdout=StringIO())

    book.refresh_from_db()
    assert book.subtitle == "Subtítulo manual"
    assert book.description == "Descrição da API"
    assert book.subjects == ["História", "Literatura"]
    assert book.provenance["subtitle"]["source"] == "manual"
    assert book.provenance["description"]["source"] == "cbl"


def test_apply_rechecks_concurrent_description_edit_under_lock(monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    book = make_book(
        library,
        cover_url="https://res.cloudinary.com/julib/manual.jpg",
        cover_id="julib/manual",
    )

    def concurrent_edit(data, lookup=None):
        Book.objects.filter(pk=book.pk).update(description="Edição manual concorrente")
        return result(data, description="Descrição da API", subjects=["Ficção"])

    monkeypatch.setattr(providers, "enrich_book", concurrent_edit)
    call_command("enrich_books", library=library.pk, delay=0, apply=True, stdout=StringIO())

    book.refresh_from_db()
    assert book.description == "Edição manual concorrente"
    assert book.subjects == ["Ficção"]
    assert "description" not in book.provenance


def test_wrong_isbn_result_is_reported_and_never_applied(monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    book = make_book(library)
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: result(
            {**data, "isbn": "9780261102217"}, description="ISBN divergente"
        ),
    )
    output = StringIO()

    call_command("enrich_books", library=library.pk, delay=0, apply=True, stdout=output)

    book.refresh_from_db()
    assert book.description == ""
    assert "divergência" in output.getvalue().lower()


def test_repeated_apply_is_idempotent_and_library_scoped(monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    other = Library.objects.create(name="Outra")
    book = make_book(
        library,
        cover_url="https://res.cloudinary.com/julib/manual.jpg",
        cover_id="julib/manual",
    )
    foreign = make_book(other)
    calls = []
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: (
            calls.append(data["isbn"])
            or result(
                data,
                subtitle="Subtítulo",
                description="Descrição",
                subjects=["Ficção"],
            )
        ),
    )

    call_command("enrich_books", library=library.pk, delay=0, apply=True, stdout=StringIO())
    call_command("enrich_books", library=library.pk, delay=0, apply=True, stdout=StringIO())

    book.refresh_from_db()
    foreign.refresh_from_db()
    assert calls == [ISBN]
    assert book.description == "Descrição"
    assert foreign.description == ""


def test_preview_emits_machine_readable_aggregate_metrics(monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    make_book(library)

    def enrich(data, lookup=None):
        lookup.providers_queried.append("cbl")
        lookup.provider_outcomes["cbl"] = "match"
        return result(data, subjects=["Ficção"])

    monkeypatch.setattr(providers, "enrich_book", enrich)
    output = StringIO()

    call_command("enrich_books", library=library.pk, delay=0, stdout=output)

    line = next(
        line.removeprefix("JSON: ")
        for line in output.getvalue().splitlines()
        if line.startswith("JSON: ")
    )
    report = json.loads(line)
    assert report["books_analyzed"] == 1
    assert report["fields_found"]["subjects"] == 1
    assert report["providers"]["cbl"]["matches"] == 1


def test_existing_provenance_is_not_reported_as_a_current_provider_match(monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    make_book(
        library,
        description="Descrição existente",
        provenance={"description": {"source": "cbl", "source_id": ISBN}},
    )

    def enrich(data, lookup=None):
        lookup.providers_queried.append("cbl")
        lookup.provider_outcomes["cbl"] = "match"
        return data

    monkeypatch.setattr(providers, "enrich_book", enrich)
    output = StringIO()

    call_command("enrich_books", library=library.pk, delay=0, stdout=output)

    line = next(
        line.removeprefix("JSON: ")
        for line in output.getvalue().splitlines()
        if line.startswith("JSON: ")
    )
    report = json.loads(line)
    assert report["fields_found"]["description"] == 0
    assert report["providers"]["cbl"]["queried"] == 1
    assert report["providers"]["cbl"]["matches"] == 1


def test_json_report_exports_per_field_preview_and_existing_statuses(tmp_path, monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    book = make_book(library, subtitle="Subtítulo manual")
    calls = []
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: (
            calls.append(data["isbn"]) or result(data, description="Descrição candidata")
        ),
    )
    report_path = tmp_path / "report.json"

    call_command(
        "enrich_books",
        library=library.pk,
        delay=0,
        report_format="json",
        report_file=str(report_path),
        stdout=StringIO(),
    )

    report = json.loads(report_path.read_text())
    assert report["mode"] == "preview"
    assert report["summary"]["books_analyzed"] == 1
    details = {row["field"]: row for row in report["details"] if row["book_id"] == book.pk}
    assert details["subtitle"]["status"] == "já preenchido"
    assert details["description"]["status"] == "seria preenchido"
    assert details["description"]["value"] == "Descrição candidata"
    assert details["description"]["provider"] == "cbl"
    assert calls == [book.isbn]
    book.refresh_from_db()
    assert book.description == ""


def test_csv_report_empty_no_results_has_header_and_summary(tmp_path, monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    make_book(library)
    monkeypatch.setattr(providers, "enrich_book", lambda data, lookup=None: data)
    report_path = tmp_path / "report.csv"

    call_command(
        "enrich_books",
        library=library.pk,
        delay=0,
        report_format="csv",
        report_file=str(report_path),
        stdout=StringIO(),
    )

    with report_path.open(newline="") as report_file:
        rows = list(csv.DictReader(report_file))
    details = [row for row in rows if row["record_type"] == "detail"]
    assert len(details) == 11
    assert {row["status"] for row in details} == {"já preenchido", "não encontrado"}
    summary = next(row for row in rows if row["record_type"] == "summary")
    assert summary["mode"] == "preview"
    assert json.loads(summary["summary"])["books_without_new_metadata"] == 1


def test_csv_report_encodes_subject_lists_as_json(tmp_path, monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    book = make_book(library)
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: result(data, subjects=["História, crítica", "Ficção"]),
    )
    report_path = tmp_path / "report.csv"
    call_command(
        "enrich_books",
        library=library.pk,
        delay=0,
        report_format="csv",
        report_file=str(report_path),
        stdout=StringIO(),
    )

    with report_path.open(newline="") as report_file:
        rows = list(csv.DictReader(report_file))
    subjects = next(
        row
        for row in rows
        if row["record_type"] == "detail"
        and row["book_id"] == str(book.pk)
        and row["field"] == "subjects"
    )
    assert json.loads(subjects["value"]) == ["História, crítica", "Ficção"]


def test_report_format_and_file_must_be_supplied_together():
    library = Library.objects.create(name="Casa")
    with pytest.raises(CommandError, match="devem ser informados juntos"):
        call_command(
            "enrich_books",
            library=library.pk,
            delay=0,
            report_format="csv",
            stdout=StringIO(),
        )


def test_unknown_author_placeholder_is_eligible_but_never_a_fill(monkeypatch):
    from library import providers
    from library.management.commands.enrich_books import missing_fields

    library = Library.objects.create(name="Casa")
    book = make_book(library, authors=["Autoria desconhecida"])
    calls = []
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: (
            calls.append(data["isbn"]) or result(data, authors=["Autoria desconhecida"])
        ),
    )

    call_command("enrich_books", library=library.pk, delay=0, apply=True, stdout=StringIO())

    book.refresh_from_db()
    assert calls == [book.isbn]
    assert "authors" in missing_fields(book)
    assert book.authors == ["Autoria desconhecida"]


def test_csv_report_neutralizes_formula_like_book_and_metadata_values(tmp_path, monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    formula_title = '=HYPERLINK("https://example.invalid")'
    make_book(library, title=formula_title)
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: result(data, description="=1+1"),
    )
    report_path = tmp_path / "report.csv"
    call_command(
        "enrich_books",
        library=library.pk,
        delay=0,
        report_format="csv",
        report_file=str(report_path),
        stdout=StringIO(),
    )

    with report_path.open(newline="") as report_file:
        rows = list(csv.DictReader(report_file))
    title = next(row for row in rows if row["record_type"] == "detail" and row["field"] == "title")
    description = next(
        row for row in rows if row["record_type"] == "detail" and row["field"] == "description"
    )
    assert title["title"] == "'" + formula_title
    assert description["value"] == "'=1+1"


def test_provider_http_429_is_counted_and_reported_as_error(tmp_path, monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    book = make_book(library)

    def rate_limited(data, lookup=None):
        url = "https://www.googleapis.com/books/v1/volumes"
        monkeypatch.setattr(
            providers,
            "bounded_get",
            lambda request_url, **kwargs: httpx.Response(
                429, request=httpx.Request("GET", request_url)
            ),
        )
        lookup.json(url, {"q": f"isbn:{book.isbn}"})
        lookup.provider_outcomes["google"] = "failure"
        return data

    monkeypatch.setattr(providers, "enrich_book", rate_limited)
    report_path = tmp_path / "report.json"
    call_command(
        "enrich_books",
        library=library.pk,
        delay=0,
        report_format="json",
        report_file=str(report_path),
        stdout=StringIO(),
    )

    report = json.loads(report_path.read_text())
    assert report["summary"]["providers"]["google"]["failures"] == 1
    description = next(
        row
        for row in report["details"]
        if row["book_id"] == book.pk and row["field"] == "description"
    )
    assert description["status"] == "erro"
    assert description["provider"] == "google"


def test_report_contains_only_requested_library(tmp_path, monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    other = Library.objects.create(name="Outra")
    book = make_book(library)
    foreign = make_book(other)
    monkeypatch.setattr(providers, "enrich_book", lambda data, lookup=None: data)
    report_path = tmp_path / "report.json"
    call_command(
        "enrich_books",
        library=library.pk,
        delay=0,
        report_format="json",
        report_file=str(report_path),
        stdout=StringIO(),
    )

    report = json.loads(report_path.read_text())
    ids = {row["book_id"] for row in report["details"]}
    assert ids == {book.pk}
    assert foreign.pk not in ids


def test_apply_report_counts_only_fields_persisted_after_locked_reread(tmp_path, monkeypatch):
    from library import providers

    library = Library.objects.create(name="Casa")
    book = make_book(library)

    def concurrent_edit(data, lookup=None):
        Book.objects.filter(pk=book.pk).update(description="Edição concorrente")
        return result(data, description="Candidata", subjects=["Ficção"])

    preview_path = tmp_path / "preview.json"
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: result(data, description="Candidata", subjects=["Ficção"]),
    )
    call_command(
        "enrich_books",
        library=library.pk,
        delay=0,
        report_format="json",
        report_file=str(preview_path),
        stdout=StringIO(),
    )

    preview = json.loads(preview_path.read_text())
    preview_description = next(
        row
        for row in preview["details"]
        if row["book_id"] == book.pk and row["field"] == "description"
    )
    assert preview_description["status"] == "seria preenchido"
    book.refresh_from_db()
    assert book.description == ""

    monkeypatch.setattr(providers, "enrich_book", concurrent_edit)
    report_path = tmp_path / "report.json"

    call_command(
        "enrich_books",
        library=library.pk,
        delay=0,
        apply=True,
        report_format="json",
        report_file=str(report_path),
        stdout=StringIO(),
    )

    report = json.loads(report_path.read_text())
    assert report["mode"] == "apply"
    assert report["summary"]["fields_filled"]["description"] == 0
    assert report["summary"]["fields_filled"]["subjects"] == 1
    details = {row["field"]: row for row in report["details"] if row["book_id"] == book.pk}
    assert details["description"]["status"] == "erro"
    assert details["description"]["value"] is None
    assert details["subjects"]["status"] == "preenchido"


def test_sandbox_apply_is_rejected_before_reading_library(monkeypatch):
    from library.models import Library

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(
        Library.objects,
        "get",
        lambda **kwargs: pytest.fail("a biblioteca não deveria ser consultada"),
    )

    with pytest.raises(CommandError, match="sandbox.*prévia"):
        call_command("enrich_books", library=99, delay=0, apply=True)


def test_sandbox_direct_preview_requires_private_json_report_before_database(monkeypatch):
    from library.management.commands import enrich_books

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(
        enrich_books,
        "validate_sandbox_connection",
        lambda: pytest.fail("relatório deve ser validado antes da conexão"),
    )
    with pytest.raises(CommandError, match="relatório JSON privado"):
        call_command("enrich_books", library=999, delay=0)


@pytest.mark.django_db(transaction=True)
def test_sandbox_preview_selects_in_read_only_transaction_and_queries_after_it(
    monkeypatch, tmp_path
):
    from library import providers

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(
        "library.management.commands.enrich_books.validate_sandbox_connection", lambda: None
    )
    library = Library.objects.create(name="Casa")
    book = make_book(library)
    original_get = Library.objects.get
    original_select = __import__(
        "library.management.commands.enrich_books", fromlist=["select_books"]
    ).select_books

    def assert_read_only():
        assert connection.in_atomic_block
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_read_only")
            assert cursor.fetchone()[0] == "on"

    def checked_get(**kwargs):
        assert_read_only()
        return original_get(**kwargs)

    def checked_select(selected_library, limit, book_ids=None):
        assert_read_only()
        return original_select(selected_library, limit, book_ids)

    def enrich(data, lookup=None):
        assert not connection.in_atomic_block
        return result(data, description="Descrição de prévia")

    monkeypatch.setattr(Library.objects, "get", checked_get)
    monkeypatch.setattr("library.management.commands.enrich_books.select_books", checked_select)
    monkeypatch.setattr(providers, "enrich_book", enrich)

    call_command(
        "enrich_books",
        library=library.pk,
        delay=0,
        report_format="json",
        report_file=str(tmp_path / "preview.json"),
        stdout=StringIO(),
    )

    book.refresh_from_db()
    assert book.description == ""


def test_sandbox_preview_report_tracks_execution_and_keeps_book_data_out_of_stdout(
    tmp_path, monkeypatch
):
    from uuid import UUID

    from library import providers

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(
        "library.management.commands.enrich_books.validate_sandbox_connection", lambda: None
    )
    library = Library.objects.create(name="Casa")
    book = make_book(library, subtitle="Subtítulo já existente")
    output = StringIO()
    report_path = tmp_path / "preview.json"
    monkeypatch.setattr(
        providers,
        "enrich_book",
        lambda data, lookup=None: result(
            data,
            description="Descrição candidata",
            subjects=["Ficção"],
        ),
    )

    call_command(
        "enrich_books",
        library=library.pk,
        limit=10,
        delay=0,
        host_delay=1.0,
        report_format="json",
        report_file=str(report_path),
        stdout=output,
    )

    report = json.loads(report_path.read_text())
    run = report["run"]
    UUID(run["id"])
    assert report["report_schema_version"] == 3
    assert run["commit"]
    assert run["version"] == "0.8.0"
    assert run["parameters"] == {
        "library": library.pk,
        "limit": 10,
        "delay": 0.0,
        "host_delay": 1.0,
        "host_429_cooldown": 30.0,
        "book_ids_replay": False,
        "mode": "preview",
    }
    assert run["provider_priority_policy"] == providers.provider_priority_policy()
    assert run["selected_book_ids"] == [book.pk]
    assert run["processed_book_ids"] == [book.pk]
    assert run["state"] == "completed"
    assert run["stop_reason"] is None
    details = {item["field"]: item for item in report["details"]}
    assert details["subtitle"]["existing_value"] == "Subtítulo já existente"
    assert details["description"]["candidate_value"] == "Descrição candidata"
    assert details["description"]["selected_provider"] == "cbl"
    assert report["summary"]["fields_by_status"]["description"]["candidate_valid"] == 1
    assert report["summary"]["fields_by_provider"]["description"]["cbl"] == 1
    terminal_summary = next(
        line.removeprefix("Resumo: ")
        for line in output.getvalue().splitlines()
        if line.startswith("Resumo: ")
    )
    assert json.loads(terminal_summary) == report["summary"]
    assert report["summary"]["books_with_inconclusive_results"] == 1
    assert report["summary"]["books_processing_completed"] == 1
    assert report["summary"]["books_search_completed"] == 0
    assert report["summary"]["books_without_new_metadata_after_completed_search"] == 0
    assert book.title not in output.getvalue()
    assert book.isbn not in output.getvalue()
    assert "Descrição candidata" not in output.getvalue()
    assert details["description"]["status"] == "candidate_valid"
    assert details["description"]["value"] == "Descrição candidata"
    assert details["subjects"]["status"] == "candidate_valid"


@pytest.mark.django_db(transaction=True)
def test_partial_sandbox_report_counts_only_books_actually_processed(tmp_path, monkeypatch):
    from library import providers

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(
        "library.management.commands.enrich_books.validate_sandbox_connection", lambda: None
    )
    library = Library.objects.create(name="Casa")
    make_book(library)
    make_book(library, isbn="9780261102217")

    def interrupt_after_first(data, lookup=None):
        for host in set(providers.PROVIDER_API_HOSTS.values()):
            for _ in range(3):
                lookup.rate_limiter.observe_failure(host)
        return result(data, description="Candidata")

    monkeypatch.setattr(providers, "enrich_book", interrupt_after_first)
    report_path = tmp_path / "partial.json"
    call_command(
        "enrich_books",
        library=library.pk,
        limit=10,
        delay=0,
        report_format="json",
        report_file=str(report_path),
        stdout=StringIO(),
    )

    summary = json.loads(report_path.read_text())["summary"]
    assert summary["books_selected"] == 2
    assert summary["books_analyzed"] == 1
    assert summary["books_not_processed"] == 1
    assert summary["books_without_new_metadata"] == 0


@pytest.mark.django_db(transaction=True)
def test_inconclusive_search_is_excluded_from_completed_search_no_match_count(
    tmp_path, monkeypatch
):
    from library import providers

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(
        "library.management.commands.enrich_books.validate_sandbox_connection", lambda: None
    )
    library = Library.objects.create(name="Casa")
    book = make_book(library)
    monkeypatch.setattr(providers, "enrich_book", lambda data, lookup=None: data)
    report_path = tmp_path / "inconclusive.json"

    call_command(
        "enrich_books",
        library=library.pk,
        limit=10,
        delay=0,
        report_format="json",
        report_file=str(report_path),
        stdout=StringIO(),
    )

    report = json.loads(report_path.read_text())
    assert report["run"]["completed_book_ids"] == [book.pk]
    assert report["run"]["search_completed_book_ids"] == []
    assert report["summary"]["books_processing_completed"] == 1
    assert report["summary"]["books_search_completed"] == 0
    assert report["summary"]["books_without_new_metadata_after_completed_search"] == 0
