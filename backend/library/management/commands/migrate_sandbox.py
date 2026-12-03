from django.core.management import call_command
from django.core.management.base import BaseCommand

from library.sandbox import validate_sandbox_connection


class Command(BaseCommand):
    help = "Aplica migrations após validar o banco PostgreSQL local do sandbox."

    def handle(self, *args, **options):
        validate_sandbox_connection()
        call_command("migrate")
