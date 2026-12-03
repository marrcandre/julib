import csv
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONVERTER = ROOT / "scripts" / "enrichment_report_csv.py"


def test_json_to_csv_is_offline_detailed_and_preserves_run_metadata(tmp_path):
    source = tmp_path / "source.json"
    destination = tmp_path / "report.csv"
    source.write_text(
        json.dumps(
            {
                "report_schema_version": 2,
                "mode": "preview",
                "summary": {"books_selected": 2},
                "run": {"id": "run-1", "commit": "abc", "state": "completed"},
                "details": [
                    {"book_id": 7, "isbn": "=1+1", "field": "title", "candidate_value": "Novo"},
                    {"book_id": 7, "isbn": "=1+1", "field": "subtitle", "candidate_value": None},
                ],
            }
        ),
        encoding="utf-8",
    )

    completed = subprocess.run(
        [sys.executable, str(CONVERTER), str(source), str(destination)],
        capture_output=True,
        text=True,
        check=True,
    )

    with destination.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 3
    assert rows[0]["record_type"] == "summary"
    assert json.loads(rows[0]["summary"]) == {"books_selected": 2}
    assert rows[0]["commit"] == "abc"
    rows = [row for row in rows if row["record_type"] == "detail"]
    assert {row["run_id"] for row in rows} == {"run-1"}
    assert {row["run_id"] for row in rows} == {"run-1"}
    assert [row["field"] for row in rows] == ["title", "subtitle"]
    assert rows[0]["isbn"] == "'=1+1"
    assert "provedor" not in completed.stdout.lower()
    assert destination.stat().st_mode & 0o777 == 0o600


def test_json_to_csv_preserves_provider_policy_and_request_diagnostics(tmp_path):
    source = tmp_path / "source.json"
    destination = tmp_path / "report.csv"
    source.write_text(
        json.dumps(
            {
                "report_schema_version": 3,
                "mode": "preview",
                "summary": {"books_search_completed": 1},
                "run": {
                    "id": "run-2",
                    "provider_priority_policy": {"brazilian": ["cbl"]},
                    "book_diagnostics": {
                        "7": {"http_requests": [{"provider": "cbl", "status_code": 200}]}
                    },
                },
                "details": [
                    {
                        "book_id": 7,
                        "effective_priority": ["cbl"],
                        "provider_attempts": [{"provider": "cbl", "outcome": "candidate_valid"}],
                        "qualitative_review": "not_performed",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    subprocess.run(
        [sys.executable, str(CONVERTER), str(source), str(destination)],
        capture_output=True,
        text=True,
        check=True,
    )

    with destination.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    summary = rows[0]
    diagnostic = next(row for row in rows if row["record_type"] == "book_diagnostic")
    detail = next(row for row in rows if row["record_type"] == "detail")
    assert json.loads(summary["provider_priority_policy"]) == {"brazilian": ["cbl"]}
    assert json.loads(diagnostic["book_diagnostics"])["http_requests"][0]["provider"] == "cbl"
    assert json.loads(detail["provider_attempts"])[0]["outcome"] == "candidate_valid"
    assert detail["qualitative_review"] == "not_performed"


def test_json_to_csv_never_overwrites_destination(tmp_path):
    source = tmp_path / "source.json"
    destination = tmp_path / "existing.csv"
    source.write_text(json.dumps({"details": []}), encoding="utf-8")
    destination.write_text("preservar", encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(CONVERTER), str(source), str(destination)],
        capture_output=True,
        text=True,
    )

    assert completed.returncode != 0
    assert destination.read_text(encoding="utf-8") == "preservar"
