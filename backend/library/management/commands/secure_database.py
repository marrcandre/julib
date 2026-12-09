"""Limit Django tables to its trusted backend role; never to Supabase client roles."""

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from psycopg import sql


class Command(BaseCommand):
    help = "Protege as tabelas Django contra Data API pública e concede DML ao runtime."

    def add_arguments(self, parser):
        parser.add_argument("--role", default="julib_app")

        parser.add_argument(
            "--tables", help="Lista separada por vírgulas de tabelas de enriquecimento."
        )

    def secure_enrichment_tables(self, cursor, role, tables, client_roles):
        allowed = {"library_enrichmentcontrolstate", "library_enrichmentapplyreceipt"}
        selected = {name.strip() for name in tables.split(",")}
        if role != "julib_app" or not selected <= allowed:
            raise CommandError("Escopo restrito exige julib_app e tabelas de enriquecimento.")
        for table in sorted(selected):
            target = sql.Identifier("public", table)
            cursor.execute("SELECT to_regclass(%s)", [f"public.{table}"])
            if not cursor.fetchone()[0]:
                raise CommandError("Tabela de enriquecimento ausente.")
            # Replace policies only on the explicit target, including stale permissive policies.
            cursor.execute(
                "SELECT policyname FROM pg_policies WHERE schemaname='public' AND tablename=%s",
                [table],
            )
            for (policy,) in cursor.fetchall():
                cursor.execute(
                    sql.SQL("DROP POLICY {} ON {}").format(sql.Identifier(policy), target)
                )
            revoke_from = sql.SQL(client_roles + ", julib_app")
            cursor.execute(sql.SQL("REVOKE ALL ON TABLE {} FROM {}").format(target, revoke_from))
            cursor.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(target))
            cursor.execute(
                sql.SQL(
                    "CREATE POLICY julib_backend_access ON {} FOR ALL TO julib_app "
                    "USING (true) WITH CHECK (true)"
                ).format(target)
            )
            cursor.execute(
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {} TO julib_app").format(
                    target
                )
            )
            cursor.execute(
                """SELECT n.nspname, s.relname FROM pg_depend d
                   JOIN pg_class s ON s.oid=d.objid AND s.relkind='S'
                   JOIN pg_namespace n ON n.oid=s.relnamespace
                   WHERE d.classid='pg_class'::regclass AND d.refclassid='pg_class'::regclass
                   AND d.refobjid=%s::regclass AND d.refobjsubid>0 AND d.deptype IN ('a','i')""",
                [f"public.{table}"],
            )
            for schema, sequence in cursor.fetchall():
                name = sql.Identifier(schema, sequence)
                cursor.execute(
                    sql.SQL("REVOKE ALL ON SEQUENCE {} FROM {}").format(name, revoke_from)
                )
                cursor.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO julib_app").format(name))
        self.stdout.write(
            self.style.SUCCESS(f"{len(selected)} tabelas de enriquecimento protegidas.")
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if connection.vendor != "postgresql":
            raise CommandError("Este comando exige PostgreSQL.")
        role = options["role"]
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls FROM pg_roles WHERE rolname=%s",
                [role],
            )
            privileges = cursor.fetchone()
            if privileges is None or any(privileges):
                raise CommandError(
                    "Role de runtime inexistente ou com privilégios administrativos."
                )
            cursor.execute("SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated')")
            public_roles = [quote(row[0]) for row in cursor.fetchall()] + ["PUBLIC"]
            client_roles = ", ".join(public_roles)
            if options["tables"] is not None:
                self.secure_enrichment_tables(cursor, role, options["tables"], client_roles)
                return
            # Applies to the migration owner; new tables start without public grants.
            cursor.execute(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM {client_roles}"
            )
            cursor.execute(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {client_roles}"
            )
            tables = {
                model._meta.db_table
                for model in apps.get_models(include_auto_created=True)
                if model._meta.managed
            }
            tables.add("django_migrations")
            present = set(connection.introspection.table_names(cursor))
            secured = 0
            for table in sorted(tables & present):
                qualified = "public." + quote(table)
                cursor.execute(f"REVOKE ALL ON TABLE {qualified} FROM {client_roles}")
                cursor.execute(f"ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY")
                cursor.execute(
                    "SELECT 1 FROM pg_policies WHERE schemaname=%s AND tablename=%s AND policyname=%s",
                    ["public", table, "julib_backend_access"],
                )
                if not cursor.fetchone():
                    cursor.execute(
                        f"CREATE POLICY julib_backend_access ON {qualified} FOR ALL TO {quote(role)} USING (true) WITH CHECK (true)"
                    )
                cursor.execute(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {qualified} TO {quote(role)}"
                )
                secured += 1
            cursor.execute(f"GRANT USAGE ON SCHEMA public TO {quote(role)}")
            # This project is dedicated to Julib; sequences are owned by its migrations.
            cursor.execute(
                f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {quote(role)}"
            )
        self.stdout.write(
            self.style.SUCCESS(
                f"{secured} tabelas Django protegidas; runtime sem privilégios de DDL."
            )
        )
