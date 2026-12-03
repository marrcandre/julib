import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLONER = ROOT / "scripts" / "clone_sandbox.py"
FINGERPRINT = ROOT / "scripts" / "sandbox_db_fingerprint.py"


def test_cloner_rejects_remote_hosts_before_any_process(tmp_path):
    proc_log = tmp_path / "called"
    fake = tmp_path / "bin"
    fake.mkdir()
    pg_dump = fake / "pg_dump"
    pg_dump.write_text(f"#!/bin/sh\ntouch {proc_log}\n", encoding="utf-8")
    pg_dump.chmod(0o755)
    env = {**os.environ, "PATH": str(fake) + os.pathsep + os.environ["PATH"]}
    result = subprocess.run(
        [
            sys.executable,
            str(CLONER),
            "--source-url",
            "postgresql://u:p@db.example/julib",
            "--target-url",
            "postgresql://u:p@127.0.0.1/julib_sandbox",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert not proc_log.exists()
    assert "u:p@" not in result.stderr


def test_fingerprint_cli_rejects_remote_database_url_before_connection():
    result = subprocess.run(
        [
            sys.executable,
            str(FINGERPRINT),
            "--database-url",
            "postgresql://julib:secret@db.example/julib",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "db.example" not in result.stderr
    assert "secret" not in result.stderr


def test_clone_url_rejects_hostaddr_service_and_hostaddr_environment(monkeypatch):
    module_spec = importlib.util.spec_from_file_location("clone_sandbox_under_test", CLONER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    for url in (
        "postgresql://julib:secret@127.0.0.1/julib?hostaddr=203.0.113.9",
        "postgresql://julib:secret@127.0.0.1/julib?service=production",
        "postgresql://julib:secret@127.0.0.1/julib?dbname=production",
        "postgresql://julib:secret@127.0.0.1/julib?host=db.example",
    ):
        with pytest.raises(ValueError):
            module.local_database_url(url, "julib")
    monkeypatch.setenv("PGHOSTADDR", "203.0.113.9")
    with pytest.raises(ValueError):
        module.local_database_url("postgresql://julib:secret@127.0.0.1/julib", "julib")


def test_fingerprint_database_url_keeps_django_url_syntax_and_pins_loopback():
    import dj_database_url

    module_spec = importlib.util.spec_from_file_location("clone_sandbox_under_test", CLONER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)

    value = module.fingerprint_database_url(
        "postgresql://julib:secret@127.0.0.1:5432/julib", "127.0.0.1"
    )
    parsed = dj_database_url.parse(value)

    assert parsed["NAME"] == "julib"
    assert parsed["OPTIONS"]["hostaddr"] == "127.0.0.1"


def test_pgpass_host_matches_pinned_service_host_for_localhost_connections():
    module_spec = importlib.util.spec_from_file_location("clone_sandbox_under_test", CLONER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    fields = module.local_database_url("postgresql://julib:secret@localhost/julib", "julib")

    assert module.pgpass_entry(fields, "127.0.0.1").startswith("127.0.0.1:5432:julib:")


@pytest.mark.django_db(transaction=True)
def test_fingerprint_only_returns_counts_hashes_and_sequence_info(monkeypatch):
    from django.core.management import call_command

    from library.management.commands import sandbox_db_fingerprint

    monkeypatch.setattr(sandbox_db_fingerprint, "validate_sandbox_connection", lambda: None)
    output = __import__("io").StringIO()
    call_command("sandbox_db_fingerprint", stdout=output)
    report = json.loads(output.getvalue())
    assert report["tables"]
    assert all("row_count" in item and "sha256" in item for item in report["tables"])
    assert "Livro" not in output.getvalue()


def test_clone_accepts_localhost_when_all_resolved_addresses_are_loopback():
    module_spec = importlib.util.spec_from_file_location("clone_sandbox_under_test", CLONER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    assert (
        module.local_database_url("postgresql://julib:secret@localhost/julib", "julib")["host"]
        == "localhost"
    )


@pytest.mark.django_db(transaction=True)
def test_fingerprint_changes_with_data_but_never_discloses_row_values():
    from django.db import connection

    from library.models import Library
    from library.sandbox_fingerprint import fingerprint

    before = fingerprint(connection)
    Library.objects.create(name="nome privado que não deve sair no fingerprint")
    after = fingerprint(connection)
    assert before != after
    serialized = json.dumps(after)
    assert "nome privado" not in serialized
    assert all(len(item["sha256"]) == 64 for item in after["tables"])


@pytest.mark.django_db(transaction=True)
def test_fingerprint_detects_public_table_and_sequence_acl_changes():
    from django.db import connection

    from library.sandbox_fingerprint import fingerprint

    before = fingerprint(connection)
    sequence = connection.ops.quote_name(
        connection.introspection.get_sequences(connection.cursor(), "library_library")[0]["name"]
    )
    with connection.cursor() as cursor:
        cursor.execute("GRANT SELECT ON TABLE library_library TO PUBLIC")
    after_table_grant = fingerprint(connection)
    with connection.cursor() as cursor:
        cursor.execute(f"GRANT USAGE ON SEQUENCE {sequence} TO PUBLIC")
    after_sequence_grant = fingerprint(connection)
    assert before["grants_sha256"] != after_table_grant["grants_sha256"]
    assert after_table_grant["grants_sha256"] != after_sequence_grant["grants_sha256"]


def test_existing_clone_target_is_preserved_without_creating_or_dropping(monkeypatch):
    module_spec = importlib.util.spec_from_file_location("clone_sandbox_under_test", CLONER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            assert "SELECT 1 FROM pg_database" in str(query)

        def fetchone(self):
            return (1,)

    class Admin:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return Cursor()

    monkeypatch.setattr(module.psycopg, "connect", lambda *args, **kwargs: Admin())
    calls = []
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: (
            calls.append(args[0])
            or subprocess.CompletedProcess(args[0], 0, '{"database":"julib"}', "")
        ),
    )
    with pytest.raises(ValueError, match="já existe"):
        module.clone(
            "postgresql://julib:secret@127.0.0.1/julib",
            "postgresql://julib:secret@127.0.0.1/julib_sandbox",
        )
    assert len(calls) == 1  # somente leitura do fingerprint da origem


def test_active_source_sessions_use_dump_restore_without_terminating_them(monkeypatch, tmp_path):
    import psycopg

    module_spec = importlib.util.spec_from_file_location("clone_sandbox_under_test", CLONER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    sql_log = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            rendered = str(query)
            sql_log.append(rendered)
            if "CREATE DATABASE" in rendered and "TEMPLATE" in rendered:
                raise psycopg.errors.ObjectInUse("source has active sessions")

        def fetchone(self):
            return None

    class Admin:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return Cursor()

    monkeypatch.setattr(module.psycopg, "connect", lambda *args, **kwargs: Admin())
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[1].endswith("sandbox_db_fingerprint.py"):
            return subprocess.CompletedProcess(args, 0, '{"database":"julib","tables":[]}', "")
        if args[0] == "pg_dump":
            Path(args[args.index("--file") + 1]).write_bytes(b"private archive")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(module.subprocess, "run", run)
    module.clone(
        "postgresql://julib:secret@127.0.0.1/julib",
        "postgresql://julib:secret@127.0.0.1/julib_sandbox",
    )
    assert any(args[0] == "pg_dump" for args in calls)
    assert any(args[0] == "pg_restore" for args in calls)
    dump_args = next(args for args in calls if args[0] == "pg_dump")
    restore_args = next(args for args in calls if args[0] == "pg_restore")
    assert "--no-acl" not in dump_args
    assert "--no-acl" not in restore_args
    assert not any("pg_terminate_backend" in statement for statement in sql_log)
    assert not any("DROP DATABASE" in statement for statement in sql_log)
