#!/usr/bin/env python3
"""Convert a private enrichment JSON report to an offline CSV."""

import argparse
import csv
import json
import os
from pathlib import Path
from typing import Any


def _cell(value: Any) -> str:
    if value is None:
        result = ""
    elif isinstance(value, (dict, list)):
        result = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        result = str(value)
    if result.lstrip("\ufeff \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + result
    return result


def convert(source: Path, destination: Path) -> int:
    report = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or not isinstance(report.get("details"), list):
        raise ValueError("JSON inválido: esperado objeto com lista details")
    run = report.get("run", {})
    rows = report["details"]
    columns = (
        "report_schema_version",
        "run_id",
        "started_at",
        "duration_seconds",
        "commit",
        "version",
        "parameters",
        "provider_priority_policy",
        "book_diagnostics",
        "selected_book_ids",
        "processed_book_ids",
        "search_completed_book_ids",
        "inconclusive_book_ids",
        "rate_limits",
        "google_books_api_key_configured",
        "google_books_api_key_used",
        "worktree_dirty",
        "worktree_changed_path_count",
        "state",
        "stop_reason",
        "mode",
        "record_type",
        "summary",
        "book_id",
        "isbn",
        "title",
        "field",
        "status",
        "existing_value",
        "candidate_value",
        "selected_provider",
        "rejection_reason",
        "value",
        "provider",
        "effective_priority",
        "provider_attempts",
        "isbn_classification",
        "qualitative_review",
    )
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=columns)
            writer.writeheader()
            metadata = {
                "report_schema_version": report.get("report_schema_version", ""),
                "run_id": run.get("id", ""),
                "started_at": run.get("started_at", ""),
                "duration_seconds": run.get("duration_seconds", ""),
                "commit": run.get("commit", ""),
                "version": run.get("version", ""),
                "parameters": _cell(run.get("parameters")),
                "provider_priority_policy": _cell(run.get("provider_priority_policy")),
                "selected_book_ids": _cell(run.get("selected_book_ids")),
                "processed_book_ids": _cell(run.get("processed_book_ids")),
                "search_completed_book_ids": _cell(
                    run.get("search_completed_book_ids")
                ),
                "inconclusive_book_ids": _cell(run.get("inconclusive_book_ids")),
                "rate_limits": _cell(report.get("rate_limits")),
                "google_books_api_key_configured": run.get(
                    "google_books_api_key_configured", ""
                ),
                "google_books_api_key_used": run.get("google_books_api_key_used", ""),
                "worktree_dirty": run.get("worktree_dirty", ""),
                "worktree_changed_path_count": run.get(
                    "worktree_changed_path_count", ""
                ),
                "state": run.get("state", ""),
                "stop_reason": run.get("stop_reason", ""),
                "mode": report.get("mode", ""),
            }
            writer.writerow(
                {
                    **metadata,
                    "record_type": "summary",
                    "summary": _cell(report.get("summary", {})),
                }
            )
            for book_id, diagnostic in run.get("book_diagnostics", {}).items():
                writer.writerow(
                    {
                        "report_schema_version": report.get(
                            "report_schema_version", ""
                        ),
                        "run_id": run.get("id", ""),
                        "mode": report.get("mode", ""),
                        "record_type": "book_diagnostic",
                        "book_id": book_id,
                        "book_diagnostics": _cell(diagnostic),
                    }
                )
            for row in rows:
                writer.writerow(
                    {
                        "report_schema_version": report.get(
                            "report_schema_version", ""
                        ),
                        "run_id": run.get("id", ""),
                        "mode": report.get("mode", ""),
                        "record_type": "detail",
                        **{key: _cell(row.get(key)) for key in columns if key in row},
                    }
                )
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return len(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("json_report", type=Path)
    parser.add_argument("csv_report", type=Path)
    args = parser.parse_args()
    try:
        count = convert(args.json_report, args.csv_report)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    print(f"CSV criado: {args.csv_report} ({count} linhas de detalhes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
