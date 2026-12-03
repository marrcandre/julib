#!/usr/bin/env python3
"""Print privacy-preserving table digests for the configured local database."""

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit


backend = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(backend))

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--database-url", help="URL PostgreSQL local; não é exibida.")
arguments = parser.parse_args()
database_url = arguments.database_url or os.environ.get(
    "JULIB_FINGERPRINT_DATABASE_URL"
)
if not database_url:
    parser.error("informe --database-url ou JULIB_FINGERPRINT_DATABASE_URL local")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from clone_sandbox import (  # noqa: E402
    FORBIDDEN_PG_ENV,
    fingerprint_database_url,
    local_database_url,
    resolve_loopback_host,
)

database_name = urlsplit(database_url).path.lstrip("/")
if database_name not in {"julib", "julib_sandbox"}:
    parser.error("fingerprint permitido somente para julib ou julib_sandbox local")
try:
    fields = local_database_url(database_url, database_name)
except ValueError as exc:
    parser.error(str(exc))
hostaddr = resolve_loopback_host(fields["host"])
database_url = fingerprint_database_url(database_url, hostaddr)
for name in FORBIDDEN_PG_ENV:
    os.environ.pop(name, None)
os.environ["DATABASE_URL"] = database_url
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()
from library.sandbox_fingerprint import fingerprint  # noqa: E402

print(__import__("json").dumps(fingerprint(), ensure_ascii=False, sort_keys=True))
