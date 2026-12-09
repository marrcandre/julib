import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

pytestmark = pytest.mark.django_db


def test_security_setup_rejects_unknown_runtime_role():
    with pytest.raises(CommandError, match="Role de runtime"):
        call_command("secure_database", role="julib_nonexistent_runtime")


def test_runtime_role_has_dml_without_public_access():
    from uuid import uuid4

    from django.db import connection
    from psycopg import sql

    from library.models import Library

    role = "julib_test_" + uuid4().hex[:12]
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
    library = Library.objects.create(name="Role test")
    call_command("secure_database", role=role)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT relrowsecurity FROM pg_class WHERE oid=%s::regclass", ["library_library"]
        )
        assert cursor.fetchone()[0] is True
        cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
        try:
            assert Library.objects.get(pk=library.pk).name == "Role test"
            cursor.execute("SELECT has_schema_privilege(current_user,'public','CREATE')")
            assert cursor.fetchone()[0] is False
        finally:
            cursor.execute("RESET ROLE")


def test_scoped_security_preserves_other_objects_and_enforces_runtime_only():
    from django.db import ProgrammingError, connection, transaction
    from psycopg import sql

    names = ["library_enrichmentcontrolstate", "library_enrichmentapplyreceipt"]

    def snapshot(cursor):
        cursor.execute(
            """SELECT relname, relacl::text, relrowsecurity, relforcerowsecurity
               FROM pg_class WHERE relnamespace='public'::regnamespace
               AND relkind IN ('r','S') AND relname <> ALL(%s) ORDER BY relname""",
            [names],
        )
        relations = cursor.fetchall()
        cursor.execute(
            """SELECT * FROM pg_policies WHERE schemaname='public'
               AND tablename <> ALL(%s) ORDER BY tablename,policyname""",
            [names],
        )
        policies = cursor.fetchall()
        cursor.execute("SELECT * FROM pg_default_acl ORDER BY oid")
        defaults = cursor.fetchall()
        cursor.execute("SELECT nspacl FROM pg_namespace WHERE nspname='public'")
        return relations, policies, defaults, cursor.fetchone()

    with connection.cursor() as cursor:
        for role in ("julib_app", "anon", "authenticated"):
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", [role])
            if not cursor.fetchone():
                cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
        # Exercise identity/serial ownership even though both current keys are non-serial.
        cursor.execute(
            "ALTER TABLE library_enrichmentcontrolstate ADD COLUMN test_seq bigint GENERATED ALWAYS AS IDENTITY"
        )
        cursor.execute("SELECT pg_get_serial_sequence('library_enrichmentcontrolstate','test_seq')")
        seq = cursor.fetchone()[0].split(".")[-1]
        cursor.execute(
            sql.SQL("GRANT ALL ON SEQUENCE {} TO PUBLIC,anon,authenticated").format(
                sql.Identifier(seq)
            )
        )
        names.append(seq)
        before = snapshot(cursor)
        for name in names[:2]:
            cursor.execute(
                sql.SQL("GRANT ALL ON {} TO anon,authenticated,PUBLIC").format(sql.Identifier(name))
            )
            cursor.execute(
                sql.SQL("CREATE POLICY unrelated ON {} USING (true)").format(sql.Identifier(name))
            )
        call_command("secure_database", role="julib_app", tables=",".join(names[:2]))
        assert snapshot(cursor) == before
        for role in ("anon", "authenticated", "julib_app"):
            for privilege in ("USAGE", "SELECT", "UPDATE"):
                cursor.execute("SELECT has_sequence_privilege(%s,%s,%s)", [role, seq, privilege])
                assert cursor.fetchone() == (role == "julib_app" and privilege == "USAGE",)
        for name in names[:2]:
            cursor.execute(
                "SELECT roles FROM pg_policies WHERE schemaname='public' AND tablename=%s", [name]
            )
            assert cursor.fetchall() == [(["julib_app"],)]
            cursor.execute("SELECT relrowsecurity FROM pg_class WHERE oid=%s::regclass", [name])
            assert cursor.fetchone() == (True,)
            for role in ("anon", "authenticated", "julib_app"):
                with transaction.atomic():
                    cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
                    query = sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(name))
                    if role == "julib_app":
                        cursor.execute(query)
                        for privilege in ("INSERT", "UPDATE", "DELETE"):
                            cursor.execute(
                                "SELECT has_table_privilege(current_user,%s,%s)", [name, privilege]
                            )
                            assert cursor.fetchone() == (True,)
                    else:
                        with pytest.raises(ProgrammingError), transaction.atomic():
                            cursor.execute(query)
                    cursor.execute("RESET ROLE")
        from uuid import uuid4

        from django.utils import timezone

        from library.models import EnrichmentApplyReceipt, EnrichmentControlState

        cursor.execute("SET LOCAL ROLE julib_app")
        control = EnrichmentControlState.objects.create(key="test", updated_at=timezone.now())
        control.tokens = 2
        control.save()
        control.delete()
        receipt = EnrichmentApplyReceipt.objects.create(
            nonce=uuid4(),
            user_id=1,
            library_id=1,
            book_id=1,
            token_expires_at=timezone.now(),
            expires_at=timezone.now(),
        )
        receipt.state = "applied"
        receipt.save()
        receipt.delete()
        cursor.execute("RESET ROLE")
        with pytest.raises(CommandError), transaction.atomic():
            call_command("secure_database", role="julib_app", tables="library_library")
