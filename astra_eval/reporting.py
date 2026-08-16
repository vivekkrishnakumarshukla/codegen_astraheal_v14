from __future__ import annotations

import csv
import json
from html import escape
from pathlib import Path
from typing import Any


def _flatten(prefix: str, value: Any, rows: list[tuple[str, Any]]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            _flatten(f"{prefix}.{key}" if prefix else str(key), item, rows)
    elif isinstance(value, (list, tuple)):
        if value and all(not isinstance(x, (dict, list, tuple)) for x in value):
            rows.append((prefix, "; ".join(str(x) for x in value)))
    elif isinstance(value, (str, int, float, bool)) or value is None:
        rows.append((prefix, value))


def write_reports(out_dir: Path, report: dict[str, Any]) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "evaluation.json"
    csv_path = out_dir / "metrics.csv"
    html_path = out_dir / "evaluation-summary.html"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    rows: list[tuple[str, Any]] = []
    _flatten("", report.get("metrics") or {}, rows)
    if report.get("judge"):
        _flatten("judge", report.get("judge"), rows)
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh); writer.writerow(["metric", "value"]); writer.writerows(rows)

    aggregate = report.get("aggregate") or {}
    deterministic = report.get("metrics") or {}
    judge = report.get("judge") or {}
    execm = deterministic.get("execution") or {}
    sections = []
    for title, data in (("Deterministic metrics", deterministic), ("Codex judge", judge), ("Native standards results", report.get("standards_results") or {}), ("Optional adapters", report.get("optional_adapters") or {})):
        sections.append(f"<h2>{escape(title)}</h2><pre>{escape(json.dumps(data, indent=2, ensure_ascii=False, default=str))}</pre>")
    html_path.write_text(
        "<!doctype html><html><head><meta charset='utf-8'><title>AstraHeal Evaluation</title>"
        "<style>body{font-family:Arial,sans-serif;max-width:1200px;margin:28px auto;padding:0 20px}"
        "table{border-collapse:collapse}td,th{border:1px solid #ddd;padding:7px}pre{white-space:pre-wrap;background:#f5f5f5;padding:14px}</style></head><body>"
        f"<h1>AstraHeal Codegen Evaluation - {escape(str(report.get('feature') or ''))}</h1>"
        f"<p><b>Overall score:</b> {escape(str(aggregate.get('score')))}</p>"
        f"<p><b>Execution:</b> {escape(str(execm.get('status') or 'UNKNOWN'))} — {escape(str(execm.get('passed',0)))} passed, {escape(str(execm.get('failed',0)))} failed, {escape(str(execm.get('skipped',0)))} skipped</p>"
        f"<p><b>Execution evidence:</b> {escape(str(execm.get('evidence_source') or 'not resolved'))} ({escape(str(execm.get('evidence_confidence') or ''))})</p>"
        f"<p><b>Normalized testcase:</b> {escape(str((report.get('reference_evidence') or {}).get('normalized_testcase') or 'not found'))}</p>"
        + "".join(sections) +
        f"<p><b>JSON:</b> {escape(str(json_path.resolve()))}<br><b>CSV:</b> {escape(str(csv_path.resolve()))}</p></body></html>",
        encoding="utf-8",
    )
    return {"json": str(json_path.resolve()), "csv": str(csv_path.resolve()), "html": str(html_path.resolve())}
