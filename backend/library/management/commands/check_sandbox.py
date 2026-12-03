import json

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection

from library.sandbox import validate_sandbox_connection


class GuardCommand(BaseCommand):
    help = "Confirma que a conexão ativa é exclusivamente julib_sandbox em loopback."

    def handle(self, *args, **options):
        validate_sandbox_connection()
        self.stdout.write("Sandbox local confirmado: julib_sandbox.")


class Command(BaseCommand):
    help = "Valida isolamento, checks e estado de migrations do sandbox sem aplicar migrations."

    def handle(self, *args, **options):
        validate_sandbox_connection()
        call_command("check", verbosity=0)
        call_command("migrate", check=True, interactive=False, verbosity=0)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM django_migrations")
            migration_count = cursor.fetchone()[0]
            cursor.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
            table_count = cursor.fetchone()[0]
            cursor.execute(
                "SELECT count(*) FROM pg_constraint WHERE connamespace = 'public'::regnamespace"
            )
            constraint_count = cursor.fetchone()[0]
            cursor.execute(
                "SELECT count(*) FROM pg_constraint WHERE connamespace = 'public'::regnamespace AND NOT convalidated"
            )
            invalid_constraints = cursor.fetchone()[0]
            cursor.execute("SELECT count(*) FROM pg_sequences WHERE schemaname = 'public'")
            sequence_count = cursor.fetchone()[0]
            cursor.execute(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='S' AND NOT has_sequence_privilege(current_user,c.oid,'USAGE')"
            )
            inaccessible_sequences = cursor.fetchone()[0]
        self.stdout.write(
            json.dumps(
                {
                    "environment": "SANDBOX LOCAL",
                    "database": "julib_sandbox",
                    "applied_migrations": migration_count,
                    "tables": table_count,
                    "constraints": constraint_count,
                    "sequences": sequence_count,
                    "unvalidated_constraints_reported": invalid_constraints,
                    "inaccessible_sequences_reported": inaccessible_sequences,
                },
                sort_keys=True,
            )
        )
