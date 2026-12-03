"""Open an interactive psql session using MIGRATION_DATABASE_URL from .env.

The connection URL is read only by this process. Its password is placed in a
0600 libpq passfile under a private temporary directory, never in psql's argv
or environment. The temporary files are removed when psql exits.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = PROJECT_ROOT / ".env"
CONNECTION_KEY = "MIGRATION_DATABASE_URL"
ALLOWED_QUERY_PARAMETERS = {
    "sslmode",
    "sslrootcert",
    "sslcert",
    "sslkey",
    "connect_timeout",
    "target_session_attrs",
    "channel_binding",
    "gssencmode",
    "application_name",
}
STRONG_SSL_MODES = {"verify-ca", "verify-full"}
INSECURE_SSL_MODES = {"disable", "allow"}


def read_env_value(path: Path, key: str) -> str:
    try:
        if path.stat().st_mode & 0o077:
            raise RuntimeError("O arquivo .env precisa ter acesso restrito ao usuário.")
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RuntimeError("Não foi possível ler o arquivo .env.") from exc

    values: list[str] = []
    for line in lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() != key:
            continue

        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].rstrip()
        values.append(value)

    if len(values) != 1 or not values[0]:
        raise RuntimeError(
            f"Defina exatamente uma entrada {key} não vazia no arquivo .env."
        )
    return values[0]


def parse_connection(url: str) -> tuple[dict[str, str], tuple[str, ...]]:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port or 5432
        username = unquote(parsed.username or "")
        password = unquote(parsed.password or "")
        database = unquote(parsed.path.lstrip("/"))
        query_items = parse_qsl(
            parsed.query, keep_blank_values=True, strict_parsing=True
        )
    except ValueError as exc:
        raise RuntimeError("MIGRATION_DATABASE_URL tem formato inválido.") from exc

    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or not host
        or not username
        or not password
        or not database
        or parsed.fragment
        or any(
            "\n" in part or "\r" in part
            for part in (host, username, password, database)
        )
    ):
        raise RuntimeError(
            "MIGRATION_DATABASE_URL precisa ser uma URL PostgreSQL válida "
            "com usuário, senha e banco."
        )

    options: dict[str, str] = {}
    for name, value in query_items:
        key = name.lower()
        if key not in ALLOWED_QUERY_PARAMETERS or key in options:
            raise RuntimeError(
                "MIGRATION_DATABASE_URL contém parâmetros repetidos ou não permitidos."
            )
        options[key] = value

    requested_ssl = options.pop("sslmode", "require").lower()
    if requested_ssl in INSECURE_SSL_MODES:
        raise RuntimeError(
            "A conexão precisa exigir TLS; sslmode não pode desativá-lo."
        )
    sslmode = requested_ssl if requested_ssl in STRONG_SSL_MODES else "require"

    environment = {
        "PGHOST": host,
        "PGPORT": str(port),
        "PGDATABASE": database,
        "PGUSER": username,
        "PGSSLMODE": sslmode,
        "PSQL_HISTORY": os.devnull,
        "PGAPPNAME": "julib-secure-psql",
    }
    for name, value in options.items():
        environment[f"PG{name.upper()}"] = value

    return environment, (
        host,
        str(port),
        database,
        username,
        password,
    )


def passfile_escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("*", "\\*")
        .replace("?", "\\?")
    )


def main() -> int:
    psql = shutil.which("psql")
    if not psql:
        print("psql não foi encontrado no PATH.", file=sys.stderr)
        return 1

    try:
        environment, fields = parse_connection(
            read_env_value(ENV_FILE, CONNECTION_KEY)
        )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    runtime_root = Path("/dev/shm")
    if not runtime_root.is_dir() or not os.access(runtime_root, os.W_OK):
        runtime_root = Path(tempfile.gettempdir())

    temp_dir = Path(tempfile.mkdtemp(prefix="julib-psql-", dir=runtime_root))
    os.chmod(temp_dir, 0o700)
    passfile = temp_dir / "pgpass"
    try:
        passfile_fd = os.open(passfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(passfile_fd, "w", encoding="utf-8") as stream:
            stream.write(":".join(passfile_escape(field) for field in fields) + "\n")

        # Start with a clean libpq environment so inherited URLs or passwords
        # cannot override the selected .env connection.
        child_environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("PG")
            and key
            not in {"DATABASE_URL", "MIGRATION_DATABASE_URL", "BACKUP_DATABASE_URL"}
        }
        child_environment.update(environment)
        child_environment["PGPASSFILE"] = str(passfile)

        print(
            "Abrindo psql com MIGRATION_DATABASE_URL do .env; "
            "a URL e a senha não serão exibidas.",
            flush=True,
        )
        return subprocess.run(
            [psql, "-X"], env=child_environment, check=False
        ).returncode
    except KeyboardInterrupt:
        return 130
    except OSError:
        print(
            "Não foi possível iniciar psql com o passfile temporário seguro.",
            file=sys.stderr,
        )
        return 1
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
