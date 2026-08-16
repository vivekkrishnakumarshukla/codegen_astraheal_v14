from __future__ import annotations

import csv
import io
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .common import ROOT, run, which
from .progress import progress

_SECRET_LINE_RE = re.compile(r"(?i)\b(password|passcode|secret|token|api[_ -]?key|pin)\b\s*[:=]\s*([^\s,;|]+)")
_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)


def _redact_for_ai(text: str) -> str:
    text = _SECRET_LINE_RE.sub(lambda m: f"{m.group(1)}=[REDACTED_RUNTIME_SECRET]", text)
    # Email-like values can be usernames. Preserve the fact that an email is used,
    # but do not require sending a configured login identity to Codex.
    return _EMAIL_RE.sub("[REDACTED_EMAIL_OR_USERNAME]", text)


def extract_source_text(path: str | Path) -> tuple[str, dict[str, Any]]:
    p = Path(path).expanduser().resolve()
    suffix = p.suffix.lower()
    meta: dict[str, Any] = {"path": str(p), "suffix": suffix, "extractor": "text"}
    if suffix in {".txt", ".md", ".markdown", ".feature", ".json", ".yaml", ".yml"}:
        return p.read_text(encoding="utf-8-sig", errors="replace"), meta
    if suffix == ".csv":
        raw = p.read_text(encoding="utf-8-sig", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(raw[:8192], delimiters=",;\t|")
        except Exception:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(raw), dialect))
        meta["extractor"] = "csv_semantic_rows"
        return "\n".join(" | ".join(str(x).strip() for x in row) for row in rows if any(str(x).strip() for x in row)), meta
    if suffix in {".xlsx", ".xlsm"}:
        import openpyxl
        wb = openpyxl.load_workbook(p, data_only=True, read_only=True)
        lines: list[str] = []
        for ws in wb.worksheets:
            lines.append(f"# SHEET: {ws.title}")
            for row in ws.iter_rows(values_only=True):
                values = [str(v).strip() if v is not None else "" for v in row]
                if any(values):
                    lines.append(" | ".join(values))
        meta["extractor"] = "xlsx_all_sheets"
        return "\n".join(lines), meta
    if suffix == ".xls":
        import xlrd
        book = xlrd.open_workbook(str(p))
        lines: list[str] = []
        for sheet in book.sheets():
            lines.append(f"# SHEET: {sheet.name}")
            for r in range(sheet.nrows):
                values = [str(sheet.cell_value(r, c)).strip() for c in range(sheet.ncols)]
                if any(values):
                    lines.append(" | ".join(values))
        meta["extractor"] = "xls_all_sheets"
        return "\n".join(lines), meta
    if suffix == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(p))
        text = "\n".join((page.extract_text() or "") for page in reader.pages).strip()
        meta["extractor"] = "pypdf_text_layer"
        meta["page_count"] = len(reader.pages)
        if not text and shutil.which("pdftotext"):
            try:
                proc = subprocess.run(["pdftotext", "-layout", str(p), "-"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
                if proc.returncode == 0 and proc.stdout.strip():
                    text = proc.stdout.strip()
                    meta["extractor"] = "pdftotext_layout"
            except Exception:
                pass
        if not text:
            meta["warning"] = "PDF has no extractable text layer. Image-only/scanned PDFs need OCR before semantic testcase normalization."
        return text, meta
    # The established source adapter already supports DOC/DOCX; keep a generic text fallback here.
    return p.read_text(encoding="utf-8", errors="replace"), meta


def assess_normalization(payload: dict[str, Any] | None, source_text: str = "") -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"score": 0.0, "low_confidence": True, "reasons": ["payload_missing"]}
    scenarios = list(payload.get("scenarios") or [])
    if not scenarios:
        return {"score": 0.0, "low_confidence": True, "reasons": ["no_scenarios"]}
    step_counts = [len(s.get("steps") or []) for s in scenarios]
    total_steps = sum(step_counts)
    empty_targets = sum(1 for s in scenarios for st in (s.get("steps") or []) if not str(st.get("target") or "").strip())
    generic_titles = sum(1 for s in scenarios if re.match(r"(?i)^(validate .+ business flow|.+ test \d+)$", str(s.get("title") or "").strip()))
    source_lines = len([line for line in source_text.splitlines() if line.strip()])
    score = 0.35
    score += min(0.20, len(scenarios) * 0.04)
    score += 0.20 if total_steps >= len(scenarios) else 0.05
    score += 0.10 if total_steps >= max(2, len(scenarios) * 2) else 0.0
    score += 0.10 if empty_targets == 0 else 0.0
    score += 0.05 if generic_titles < len(scenarios) else 0.0
    reasons: list[str] = []
    if source_lines >= 25 and len(scenarios) == 1 and total_steps <= 2:
        score -= 0.25; reasons.append("large_source_collapsed_to_one_small_scenario")
    if total_steps == 0:
        score -= 0.35; reasons.append("no_executable_steps")
    if empty_targets:
        score -= min(0.20, empty_targets * 0.03); reasons.append("empty_step_targets")
    if generic_titles == len(scenarios):
        reasons.append("all_titles_generic")
    score = max(0.0, min(1.0, score))
    return {"score": round(score, 3), "low_confidence": score < 0.62, "reasons": reasons, "scenario_count": len(scenarios), "step_count": total_steps}


def _extract_json_object(text: str) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    fences = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.I | re.S)
    for candidate in reversed(fences):
        try:
            data = json.loads(candidate)
            if isinstance(data, dict): return data
        except Exception:
            pass
    starts = [m.start() for m in re.finditer(r"\{", raw)]
    for start in starts:
        depth = 0; in_str = False; esc = False
        for i in range(start, len(raw)):
            ch = raw[i]
            if in_str:
                if esc: esc = False
                elif ch == "\\": esc = True
                elif ch == '"': in_str = False
                continue
            if ch == '"': in_str = True
            elif ch == "{": depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(raw[start:i+1])
                        if isinstance(data, dict): return data
                    except Exception:
                        break
    return None


def _canonicalize_ai_payload(data: dict[str, Any], feature: str) -> dict[str, Any]:
    # Reuse the established enterprise action/target parser so AI only decides
    # document semantics/record boundaries; deterministic code still canonicalizes steps.
    from qa_pipeline.modules.playwright_ts_generator.enterprise_add_new_tests import _scenario_id, _step_from_text
    scenarios: list[dict[str, Any]] = []
    for idx, raw in enumerate(list(data.get("scenarios") or []), 1):
        if not isinstance(raw, dict):
            continue
        page = str(raw.get("page") or raw.get("screen") or raw.get("module") or "Home")
        steps: list[dict[str, Any]] = []
        for step in list(raw.get("steps") or []):
            if isinstance(step, str):
                parsed = _step_from_text(step, page)
            elif isinstance(step, dict):
                description = str(step.get("description") or step.get("instruction") or step.get("step") or step.get("target") or "").strip()
                parsed = _step_from_text(description, page) if description else {}
                for key in ("action", "target", "value", "expected", "step_number"):
                    if step.get(key) not in (None, ""):
                        parsed[key] = step.get(key)
                if re.search(r"(?i)(password|passcode|secret|token|pin)", str(parsed.get("target") or "")):
                    parsed.pop("value", None)
                    parsed["value_sensitive"] = True
            else:
                continue
            if parsed.get("target") or parsed.get("action") == "goto":
                steps.append(parsed)
        title = str(raw.get("title") or raw.get("name") or raw.get("objective") or f"{feature} test {idx}").strip()
        scenarios.append({
            "id": _scenario_id(feature, idx, str(raw.get("id") or raw.get("case_id") or "")),
            "title": title,
            "feature": feature,
            "page": page,
            "priority": str(raw.get("priority") or "medium").lower(),
            "preconditions": [str(x) for x in (raw.get("preconditions") or []) if str(x).strip()] if isinstance(raw.get("preconditions"), list) else ([str(raw.get("preconditions"))] if raw.get("preconditions") else []),
            "steps": steps,
            "expected_result": str(raw.get("expected_result") or raw.get("expected") or raw.get("pass_criteria") or "Expected business result should be verified."),
        })
    return {
        "feature": feature,
        "source_type": "module2_uploaded",
        "source_format": "schema_free_ai_normalized",
        "scenario_count": len(scenarios),
        "scenarios": scenarios,
        "normalization_engine": "codex_semantic_fallback",
    }


def normalize_with_codex(path: str | Path, feature: str, *, source_mode: str = "auto") -> dict[str, Any]:
    codex = which("codex")
    text, extraction = extract_source_text(path)
    if not text.strip():
        return {"ok": False, "reason": "source_text_unavailable", "source_extraction": extraction, "message": extraction.get("warning") or "No extractable testcase text was found."}
    if not codex:
        return {"ok": False, "reason": "codex_unavailable", "source_extraction": extraction, "message": "Deterministic normalization was low-confidence and Codex CLI is unavailable for semantic layout inference."}
    bounded = _redact_for_ai(text[:120000])
    prompt = f"""
You are AstraHeal's Functional Testcase Intake normalizer. Infer testcase semantics from an arbitrary user-authored document layout. The file may be TXT, Markdown, CSV, Excel converted to rows, or PDF text. It may use unexpected headings, vertical key/value forms, repeated blocks, one testcase per row, multiple steps in a cell, or prose.

Do NOT invent business steps that are not supported by the source. Preserve source order. Separate distinct testcases when the document indicates distinct cases/scenarios. Treat Given/When/Then as steps. Never reproduce literal passwords, passcodes, secrets, tokens, API keys or PINs; represent credential actions as instructions with no literal secret value.

Return ONLY one JSON object with this exact top-level shape:
{{
  "scenarios": [
    {{
      "id": "optional source id",
      "title": "business testcase title",
      "page": "page/module if inferable, else Home",
      "priority": "low|medium|high if inferable",
      "preconditions": ["..."],
      "steps": [
        {{"step_number":"1", "description":"source-supported action", "expected":"optional step expectation"}}
      ],
      "expected_result": "final expected result"
    }}
  ]
}}

Feature hint: {feature}
Source mode hint: {source_mode}

SOURCE DOCUMENT (secret-like values redacted):
---
{bounded}
---
""".strip()
    progress("Intake", "Codex CLI is interpreting the unusual testcase layout", 12, force=True)
    result = run([codex, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "-"], cwd=ROOT, input_text=prompt, timeout=600)
    progress("Intake", f"Codex testcase normalization {'completed' if result.get('ok') else 'failed'}", 15, force=True)
    data = _extract_json_object(result.get("stdout") or "") if result.get("ok") else None
    if not data:
        return {"ok": False, "reason": "codex_normalization_failed", "source_extraction": extraction, "codex": {"returncode": result.get("returncode"), "stderr": (result.get("stderr") or "")[-3000:]}}
    payload = _canonicalize_ai_payload(data, feature)
    quality = assess_normalization(payload, text)
    if not payload.get("scenario_count"):
        return {"ok": False, "reason": "codex_returned_no_scenarios", "source_extraction": extraction, "quality": quality}
    return {"ok": True, "payload": payload, "source_extraction": extraction, "quality": quality}
