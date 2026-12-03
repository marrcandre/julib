import json

from django.core.management.base import BaseCommand

from library.sandbox import validate_sandbox_connection
from library.sandbox_fingerprint import fingerprint


class Command(BaseCommand):
    help = "Exibe contagens e hashes da base PostgreSQL atual, sem valores de linhas."

    def handle(self, *args, **options):
        validate_sandbox_connection()
        self.stdout.write(json.dumps(fingerprint(), ensure_ascii=False, sort_keys=True))
