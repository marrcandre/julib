import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_make_sandbox_targets_use_dedicated_ports_and_never_apply():
    output = subprocess.run(
        [
            "make",
            "-n",
            "backend-sandbox",
            "frontend-sandbox",
            "enrich-sandbox",
            "migrate-sandbox",
            "ENRICH_LIBRARY=5",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert ".env.sandbox" in output
    assert "127.0.0.1:8001" in output
    assert "5174" in output
    assert "--apply" not in output
    assert "ARGS" not in output
    assert "CLOUDINARY_URL" in output
    assert "SUPABASE" in output
    assert "GOOGLE_BOOKS_API_KEY" in output
    assert "manage.py migrate_sandbox" in output
    assert "manage.py migrate\n" not in output


def test_sandbox_example_contains_only_local_nonsecret_configuration():
    example = (ROOT / ".env.sandbox.example").read_text(encoding="utf-8")
    assert "127.0.0.1:5432/julib_sandbox" in example
    assert "SANDBOX_MODE=true" in example
    assert "DEBUG=true" in example
    assert "SUPABASE" not in example
    assert "CLOUDINARY" not in example


def test_sandbox_cookie_names_are_separate_from_development():
    import os
    import subprocess
    import sys

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from config import settings; print(settings.SESSION_COOKIE_NAME); print(settings.CSRF_COOKIE_NAME)",
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "backend"), "SANDBOX_MODE": "true"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == ["julib_sandbox_session", "julib_sandbox_csrf"]
