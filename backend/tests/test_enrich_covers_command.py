import pytest
from django.core.management import call_command
from django.core.management.base import CommandError


def test_sandbox_rejects_enrich_covers_before_reading_books(settings):
    settings.SANDBOX_MODE = True
    with pytest.raises(CommandError, match="sandbox"):
        call_command("enrich_covers", library=1)
