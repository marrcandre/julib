import json
import socket

import pytest
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError

from library.sandbox import validate_sandbox_connection


class FakeConnection:
    vendor = "postgresql"

    def __init__(
        self, host="127.0.0.1", name="julib_sandbox", current="julib_sandbox", options=None
    ):
        self.settings_dict = {"HOST": host, "NAME": name, "OPTIONS": options or {}}
        self.current = current

    def cursor(self):
        return FakeCursor(self.current)


class FakeCursor:
    def __init__(self, current):
        self.current = current

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql):
        assert sql == "SELECT current_database()"

    def fetchone(self):
        return (self.current,)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_validates_loopback_sandbox(monkeypatch, host):
    from django.conf import settings

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(settings, "DEBUG", True)
    if host == "localhost":
        monkeypatch.setattr(
            socket, "getaddrinfo", lambda *_, **__: [(None, None, None, None, ("127.0.0.1", 0))]
        )
    validate_sandbox_connection(FakeConnection(host=host))


@pytest.mark.parametrize(
    "sandbox,debug,host,name,current",
    [
        (False, True, "127.0.0.1", "julib_sandbox", "julib_sandbox"),
        (True, False, "127.0.0.1", "julib_sandbox", "julib_sandbox"),
        (True, True, "127.0.0.1", "julib", "julib"),
        (True, True, "db.example.com", "julib_sandbox", "julib_sandbox"),
        (True, True, "", "julib_sandbox", "julib_sandbox"),
        (True, True, "127.0.0.1", "julib_sandbox", "julib"),
    ],
)
def test_rejects_non_sandbox_connections(monkeypatch, sandbox, debug, host, name, current):
    from django.conf import settings

    monkeypatch.setattr(settings, "SANDBOX_MODE", sandbox, raising=False)
    monkeypatch.setattr(settings, "DEBUG", debug)
    with pytest.raises(CommandError):
        validate_sandbox_connection(FakeConnection(host, name, current))


def test_rejects_hostname_with_any_non_loopback_address(monkeypatch):
    from django.conf import settings

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(settings, "DEBUG", True)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_, **__: [(None, None, None, None, ("10.0.0.1", 0))],
    )
    with pytest.raises(CommandError):
        validate_sandbox_connection(FakeConnection("db.internal"))


def test_rejects_unix_socket_and_dns_failure(monkeypatch):
    from django.conf import settings

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(settings, "DEBUG", True)
    with pytest.raises(CommandError):
        validate_sandbox_connection(FakeConnection("/var/run/postgresql"))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: (_ for _ in ()).throw(OSError()))
    with pytest.raises(CommandError):
        validate_sandbox_connection(FakeConnection("unknown.local"))


def test_rejects_non_postgres_driver(monkeypatch):
    from django.conf import settings

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(settings, "DEBUG", True)
    connection = FakeConnection()
    connection.vendor = "sqlite"
    with pytest.raises(CommandError):
        validate_sandbox_connection(connection)


def test_rejects_hostaddr_and_service_connection_overrides(monkeypatch):
    from django.conf import settings

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(settings, "DEBUG", True)
    for options in (
        {"hostaddr": "203.0.113.9"},
        {"service": "production"},
        {"dbname": "julib"},
    ):
        with pytest.raises(CommandError):
            validate_sandbox_connection(FakeConnection(options=options))
    monkeypatch.setenv("PGHOSTADDR", "203.0.113.9")
    with pytest.raises(CommandError):
        validate_sandbox_connection(FakeConnection())


def test_sandbox_blocks_cloudinary_signature_even_with_credentials(monkeypatch):
    from django.conf import settings

    from library import media
    from library.models import Library

    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setenv("CLOUDINARY_URL", "cloudinary://present")
    with pytest.raises(ValidationError, match="Cloudinary.*bloqueadas"):
        media.signature(Library(pk=1))


def test_sandbox_request_boundary_checks_database_before_view(monkeypatch):
    from django.conf import settings
    from django.http import HttpResponse
    from django.test import RequestFactory

    from library import middleware

    called = []
    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(
        middleware,
        "validate_sandbox_connection",
        lambda: called.append("guard"),
    )
    response = middleware.SandboxDatabaseGuardMiddleware(
        lambda request: HttpResponse("view reached")
    )(RequestFactory().get("/api/v1/health/ready"))

    assert response.status_code == 200
    assert response.content == b"view reached"
    assert called == ["guard"]


def test_sandbox_request_boundary_fails_closed_without_reaching_view(monkeypatch):
    from django.conf import settings
    from django.core.management.base import CommandError
    from django.test import RequestFactory

    from library import middleware

    reached = []
    monkeypatch.setattr(settings, "SANDBOX_MODE", True, raising=False)
    monkeypatch.setattr(
        middleware,
        "validate_sandbox_connection",
        lambda: (_ for _ in ()).throw(CommandError("wrong database")),
    )
    response = middleware.SandboxDatabaseGuardMiddleware(lambda request: reached.append(True))(
        RequestFactory().get("/api/v1/catalog")
    )

    assert response.status_code == 503
    assert json.loads(response.content) == {"detail": "Sandbox local indisponível."}
    assert reached == []


def test_sandbox_migrate_command_guards_and_migrates_in_same_process(monkeypatch):
    from library.management.commands import migrate_sandbox

    calls = []
    monkeypatch.setattr(
        migrate_sandbox, "validate_sandbox_connection", lambda: calls.append("guard")
    )
    monkeypatch.setattr(migrate_sandbox, "call_command", lambda name: calls.append(name))

    migrate_sandbox.Command().handle()

    assert calls == ["guard", "migrate"]
