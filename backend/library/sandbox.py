"""Fail-closed checks for the isolated local enrichment sandbox."""

import ipaddress
import os
import socket

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError
from django.db import connection as default_connection


def validate_sandbox_connection(connection=default_connection) -> None:
    """Require explicit debug sandbox mode and a loopback PostgreSQL julib_sandbox."""
    if not getattr(settings, "SANDBOX_MODE", False) or not settings.DEBUG:
        raise CommandError("Sandbox exige SANDBOX_MODE=true e DEBUG=true.")
    if connection.vendor != "postgresql":
        raise CommandError("Sandbox exige PostgreSQL local.")
    configured_name = connection.settings_dict.get("NAME")
    if configured_name != "julib_sandbox":
        raise CommandError("A base configurada precisa se chamar julib_sandbox.")
    unsafe_environment = (
        "PGHOSTADDR",
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGPASSFILE",
        "PGHOST",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGPASSWORD",
        "PGOPTIONS",
        "PGTARGETSESSIONATTRS",
    )
    if any(os.environ.get(name) for name in unsafe_environment):
        raise CommandError("Variáveis PostgreSQL herdadas podem redirecionar a conexão sandbox.")
    options = connection.settings_dict.get("OPTIONS") or {}
    unsafe_options = {
        "host",
        "hostaddr",
        "port",
        "dbname",
        "user",
        "password",
        "service",
        "servicefile",
        "passfile",
        "dsn",
        "conninfo",
    }
    if any(str(key).lower() in unsafe_options and value for key, value in options.items()):
        raise CommandError("Opções PostgreSQL de redirecionamento são proibidas no sandbox.")
    host = connection.settings_dict.get("HOST")
    if not isinstance(host, str) or not host.strip() or host.startswith("/"):
        raise CommandError("Sandbox exige host TCP de loopback; socket/host vazio recusado.")
    try:
        addresses = {
            ipaddress.ip_address(str(item[4][0]).split("%", 1)[0])
            for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        }
    except (OSError, ValueError, IndexError):
        raise CommandError("Não foi possível validar o host local do PostgreSQL.") from None
    if not addresses or not all(address.is_loopback for address in addresses):
        raise CommandError("Host do sandbox deve resolver exclusivamente para loopback.")
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            current_name = cursor.fetchone()[0]
    except Exception:
        raise CommandError("Não foi possível confirmar a base PostgreSQL do sandbox.") from None
    if current_name != "julib_sandbox":
        raise CommandError("A conexão ativa não está em julib_sandbox.")
    raw_connection = getattr(connection, "connection", None)
    if raw_connection is not None:
        active_address = getattr(getattr(raw_connection, "info", None), "hostaddr", None)
        try:
            if not active_address or not ipaddress.ip_address(active_address).is_loopback:
                raise ValueError
        except ValueError:
            raise CommandError(
                "A conexão PostgreSQL ativa não confirmou um endereço de loopback."
            ) from None


def cloudinary_write_allowed() -> None:
    if getattr(settings, "SANDBOX_MODE", False):
        raise ValidationError("Operações de escrita no Cloudinary estão bloqueadas no sandbox.")
