import pytest
from django.conf import settings


def test_sandbox_mode_is_an_explicit_local_setting(monkeypatch):
    monkeypatch.setattr(settings, "SANDBOX_MODE", False)
    assert settings.SANDBOX_MODE is False
    monkeypatch.setattr(settings, "SANDBOX_MODE", True)
    assert settings.SANDBOX_MODE is True


@pytest.mark.django_db
def test_sandbox_apply_is_blocked_before_any_book_query(monkeypatch):
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from library.models import Library

    monkeypatch.setattr(settings, "SANDBOX_MODE", True)
    monkeypatch.setattr(
        Library.objects,
        "get",
        lambda **kwargs: pytest.fail("não deveria consultar biblioteca em --apply sandbox"),
    )
    with pytest.raises(CommandError, match="--apply foi bloqueado"):
        call_command("enrich_books", library=101, apply=True)
