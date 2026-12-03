#!/usr/bin/env python3
"""Clone a local julib PostgreSQL database into julib_sandbox without deleting data."""

import argparse
import ipaddress
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

FORBIDDEN_PG_ENV = (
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


def local_database_url(value: str, expected_name: str) -> dict[str, str]:
    if any(os.environ.get(name) for name in FORBIDDEN_PG_ENV):
        raise ValueError(
            "Variáveis PostgreSQL herdadas podem redirecionar a conexão local."
        )
    parsed = urlsplit(value)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("A URL precisa usar PostgreSQL.")
    host = parsed.hostname or ""
    if not host:
        raise ValueError("A URL de clonagem precisa declarar um host local explícito.")
    resolve_loopback_host(host)
    name = parsed.path.lstrip("/")
    if name != expected_name:
        raise ValueError(f"Nome de banco inesperado; esperado {expected_name}.")
    fields = conninfo_to_dict(value)
    if fields.get("dbname") != expected_name or fields.get("host") != host:
        raise ValueError(
            "As opções efetivas de banco e host devem corresponder à URL local."
        )
    if any(
        fields.get(name) for name in ("hostaddr", "service", "servicefile", "passfile")
    ):
        raise ValueError(
            "Opções PostgreSQL de serviço/hostaddr são proibidas na clonagem."
        )
    return fields


def fingerprint_database_url(database_url: str, hostaddr: str) -> str:
    """Keep a valid PostgreSQL URL while pinning the already-validated loopback IP."""
    parsed = urlsplit(database_url)
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key != "hostaddr"
    ]
    query.append(("hostaddr", hostaddr))
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment)
    )


def pgpass_entry(fields: dict[str, str], pinned_host: str) -> str:
    values = (
        pinned_host,
        fields.get("port", "5432"),
        fields.get("dbname", "*"),
        fields.get("user", "*"),
        fields.get("password", ""),
    )
    return ":".join(str(value).replace("\\", "\\\\").replace(":", "\\:") for value in values)


def resolve_loopback_host(host: str) -> str:
    try:
        addresses = {
            ipaddress.ip_address(row[4][0].split("%", 1)[0])
            for row in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        }
    except (OSError, ValueError, IndexError):
        raise ValueError(
            "Não foi possível resolver o host local da clonagem."
        ) from None
    if not addresses or not all(address.is_loopback for address in addresses):
        raise ValueError("Clonagem permitida somente em host de loopback explícito.")
    return str(min(addresses, key=lambda address: (address.version, int(address))))


def clone(source_url: str, target_url: str) -> None:
    source = local_database_url(source_url, "julib")
    target = local_database_url(target_url, "julib_sandbox")
    if source.get("host") != target.get("host") or source.get(
        "port", "5432"
    ) != target.get("port", "5432"):
        raise ValueError(
            "Origem e destino devem usar a mesma instância PostgreSQL local."
        )
    source_hostaddr = resolve_loopback_host(source["host"])
    target_hostaddr = resolve_loopback_host(target["host"])
    admin_source = make_conninfo(
        source_url, dbname="postgres", hostaddr=source_hostaddr
    )
    admin_target = make_conninfo(
        target_url, dbname="postgres", hostaddr=target_hostaddr
    )
    fingerprint_tool = Path(__file__).with_name("sandbox_db_fingerprint.py")

    def capture_fingerprint(database_url: str) -> dict:
        result = subprocess.run(
            [sys.executable, str(fingerprint_tool)],
            env={**os.environ, "JULIB_FINGERPRINT_DATABASE_URL": database_url},
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise RuntimeError(
                "Não foi possível obter fingerprint local de origem/destino."
            )
        return json.loads(result.stdout)

    source_fingerprint = capture_fingerprint(source_url)
    with psycopg.connect(admin_source, autocommit=True) as admin:
        with admin.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", ("julib_sandbox",)
            )
            if cursor.fetchone():
                raise ValueError(
                    "Destino julib_sandbox já existe; nenhum dado foi alterado."
                )
            try:
                cursor.execute(
                    sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                        sql.Identifier("julib_sandbox"),
                        sql.Identifier("julib"),
                    )
                )
                target_fingerprint = capture_fingerprint(target_url)
                if {k: v for k, v in source_fingerprint.items() if k != "database"} != {
                    k: v for k, v in target_fingerprint.items() if k != "database"
                }:
                    raise RuntimeError(
                        "Fingerprint divergiu; julib_sandbox foi preservado para inspeção."
                    )
                return
            except psycopg.Error:
                # Template cloning can fail if source sessions exist; never terminate them.
                pass

    with tempfile.TemporaryDirectory(prefix="julib-sandbox-") as temp_dir:
        archive = Path(temp_dir) / "julib.dump"
        service_file = Path(temp_dir) / "pg_service.conf"
        password_file = Path(temp_dir) / "pgpass"
        services = []
        passwords = []
        for service_name, fields in (
            ("julib_source", source),
            ("julib_target", target),
        ):
            pinned_host = (
                source_hostaddr if service_name == "julib_source" else target_hostaddr
            )
            entries = {
                key: str(fields[key]) for key in ("port", "user") if fields.get(key)
            }
            entries["host"] = pinned_host
            entries["hostaddr"] = pinned_host
            entries["dbname"] = fields.get("dbname", "")
            services.append(
                "["
                + service_name
                + "]\n"
                + "\n".join(f"{k}={v}" for k, v in entries.items())
            )
            passwords.append(pgpass_entry(fields, pinned_host))
        service_file.write_text("\n\n".join(services) + "\n", encoding="utf-8")
        password_file.write_text("\n".join(passwords) + "\n", encoding="utf-8")
        service_file.chmod(0o600)
        password_file.chmod(0o600)
        process_env = {
            **{
                key: value
                for key, value in os.environ.items()
                if key not in FORBIDDEN_PG_ENV
            },
            "PGSERVICEFILE": str(service_file),
            "PGPASSFILE": str(password_file),
        }
        dump = subprocess.run(
            [
                "pg_dump",
                "--format=custom",
                "--no-owner",
                "--dbname",
                "service=julib_source",
                "--file",
                str(archive),
            ],
            env=process_env,
            capture_output=True,
        )
        if dump.returncode:
            raise RuntimeError(
                "pg_dump local falhou; origem preservada e destino não criado."
            )
        with psycopg.connect(admin_target, autocommit=True) as admin:
            with admin.cursor() as cursor:
                cursor.execute(
                    "SELECT 1 FROM pg_database WHERE datname = %s", ("julib_sandbox",)
                )
                if cursor.fetchone():
                    raise ValueError(
                        "Destino surgiu durante a clonagem; nenhum banco foi removido."
                    )
                cursor.execute(
                    sql.SQL("CREATE DATABASE {}").format(
                        sql.Identifier("julib_sandbox")
                    )
                )
        restored = subprocess.run(
            [
                "pg_restore",
                "--no-owner",
                "--dbname",
                "service=julib_target",
                str(archive),
            ],
            env=process_env,
            capture_output=True,
        )
        if restored.returncode:
            raise RuntimeError(
                "pg_restore falhou. O sandbox parcial foi preservado para inspeção; "
                "não execute novamente nem remova dados automaticamente."
            )
        target_fingerprint = capture_fingerprint(target_url)
        if {k: v for k, v in source_fingerprint.items() if k != "database"} != {
            k: v for k, v in target_fingerprint.items() if k != "database"
        }:
            raise RuntimeError(
                "Fingerprint divergiu; julib_sandbox foi preservado para inspeção."
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-url", default=os.environ.get("JULIB_LOCAL_SOURCE_URL")
    )
    parser.add_argument(
        "--target-url", default=os.environ.get("JULIB_SANDBOX_DATABASE_URL")
    )
    args = parser.parse_args()
    if not args.source_url or not args.target_url:
        parser.error("configure JULIB_LOCAL_SOURCE_URL e JULIB_SANDBOX_DATABASE_URL")
    try:
        clone(args.source_url, args.target_url)
    except (ValueError, RuntimeError, psycopg.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("julib_sandbox foi criado a partir da base PostgreSQL local julib.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
