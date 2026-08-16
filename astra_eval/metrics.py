from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

SEMANTIC_LOCATOR_PATTERNS = {
    "test_id": re.compile(r"\bgetByTestId\s*\("),
    "role": re.compile(r"\bgetByRole\s*\("),
    "label": re.compile(r"\bgetByLabel\s*\("),
    "placeholder": re.compile(r"\bgetByPlaceholder\s*\("),
    "alt_text": re.compile(r"\bgetByAltText\s*\("),
    "title": re.compile(r"\bgetByTitle\s*\("),
    "text": re.compile(r"\bgetByText\s*\("),
}
# AstraHeal frameworks can store locators as data objects rather than direct
# Playwright getBy* calls. Count those definitions as first-class locator evidence.
LOCATOR_DEFINITION_RE = re.compile(
    r"strategy\s*:\s*['\"]([^'\"]+)['\"]\s*,\s*value\s*:\s*['\"]([^'\"]+)['\"]", re.I
)
SEMANTIC_DEFINITION_STRATEGIES = {
    "testid": "test_id", "test_id": "test_id", "role": "role", "label": "label",
    "placeholder": "placeholder", "alttext": "alt_text", "alt_text": "alt_text",
    "title": "title", "text": "text",
}

LOCATOR_STRATEGY_WEIGHTS = {
    "test_id": 1.00,
    "role": 0.98,
    "label": 0.95,
    "placeholder": 0.88,
    "alt_text": 0.86,
    "title": 0.84,
    "text": 0.80,
}
RAW_LOCATOR_BASE_WEIGHT = 0.55
RAW_LOCATOR_RE = re.compile(r"\b(?:page\.)?locator\s*\(\s*([`\"'])(.*?)\1", re.S)
XPATH_RE = re.compile(r"(?:xpath\s*=|//[A-Za-z*]|/html(?:/|\[))", re.I)
POSITIONAL_RE = re.compile(r"\.(?:nth|first|last)\s*\(|:nth-(?:child|of-type)\s*\(", re.I)
DYNAMIC_CLASS_RE = re.compile(r"(?:css-[a-z0-9_-]{4,}|Mui[A-Za-z]+-[a-z0-9_-]*\d{2,}|_[a-f0-9]{6,})", re.I)
DYNAMIC_ID_RE = re.compile(r"#[A-Za-z_-]*\d{5,}[A-Za-z0-9_-]*")
HARD_WAIT_RE = re.compile(r"waitForTimeout\s*\(", re.I)
SKIP_RE = re.compile(r"\btest\.(?:skip|fixme)\s*\(", re.I)
TODO_RE = re.compile(r"\b(?:TODO|FIXME|PLACEHOLDER)\b", re.I)
SECRET_RE = re.compile(
    r"(?i)(?:password|passcode|secret|api[_-]?key|token|pin)\s*[:=]\s*[`\"'][^`\"']{3,}[`\"']"
)

BROAD_ROUTE_RE = re.compile(r"(?:\bpage|\bcontext|\bbrowserContext)\.route\s*\(\s*[`\"']\*\*/\*", re.I)
ROUTE_FULFILL_RE = re.compile(r"\b(?:route|r)\.fulfill\s*\(", re.I)
HTML_PAYLOAD_RE = re.compile(r"(?:contentType\s*:\s*['\"]text/html|<!doctype\s+html|<html\b|<body\b)", re.I)
SET_CONTENT_RE = re.compile(r"\bpage\.setContent\s*\(", re.I)
DATA_HTML_RE = re.compile(r"data:text/html", re.I)


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def safe_ratio(numerator: float, denominator: float, *, empty: float = 1.0) -> float:
    if not denominator:
        return float(empty)
    return float(numerator) / float(denominator)


def prf(tp: int, fp: int, fn: int) -> dict[str, float | int]:
    precision = safe_ratio(tp, tp + fp, empty=1.0 if fn == 0 else 0.0)
    recall = safe_ratio(tp, tp + fn, empty=1.0 if fp == 0 else 0.0)
    f1 = 0.0 if precision + recall == 0 else (2 * precision * recall) / (precision + recall)
    return {
        "tp": int(tp), "fp": int(fp), "fn": int(fn),
        "precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4),
    }


def harmonic_mean(values: Iterable[float]) -> float:
    vals = [float(v) for v in values if v is not None and float(v) >= 0]
    if not vals or any(v == 0 for v in vals):
        return 0.0
    return len(vals) / sum(1.0 / v for v in vals)


def _count(regex: re.Pattern[str], text: str) -> int:
    return len(regex.findall(text or ""))


def scan_code_quality(files: list[Path]) -> dict[str, Any]:
    totals: dict[str, int] = {
        "files_scanned": 0, "semantic_locators": 0, "raw_locators": 0,
        "locator_definitions": 0, "xpath": 0, "positional": 0, "dynamic_css": 0, "dynamic_id": 0,
        "hard_wait": 0, "skip_or_fixme": 0, "todo_placeholder": 0, "secret_literal": 0,
    }
    by_strategy = {key: 0 for key in SEMANTIC_LOCATOR_PATTERNS}
    definition_breakdown: dict[str, int] = {}
    findings: list[dict[str, Any]] = []
    for path in files:
        if not path.exists() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        totals["files_scanned"] += 1
        for key, pattern in SEMANTIC_LOCATOR_PATTERNS.items():
            c = _count(pattern, text); by_strategy[key] += c; totals["semantic_locators"] += c
        raws = RAW_LOCATOR_RE.findall(text)
        totals["raw_locators"] += len(raws)
        raw_selector_text = "\n".join(body for _, body in raws)

        # Parse AstraHeal LocatorDefinition repositories, e.g.
        # { strategy: 'text', value: 'Elements' }.
        for strategy, value in LOCATOR_DEFINITION_RE.findall(text):
            s = re.sub(r"[^a-z_]", "", strategy.lower())
            totals["locator_definitions"] += 1
            definition_breakdown[s] = definition_breakdown.get(s, 0) + 1
            semantic_key = SEMANTIC_DEFINITION_STRATEGIES.get(s)
            if semantic_key:
                totals["semantic_locators"] += 1
                by_strategy[semantic_key] += 1
            else:
                totals["raw_locators"] += 1
                if s == "xpath" or XPATH_RE.search(value): totals["xpath"] += 1
                if s in {"css", "selector"}:
                    totals["dynamic_css"] += _count(DYNAMIC_CLASS_RE, value)
                    totals["dynamic_id"] += _count(DYNAMIC_ID_RE, value)

        checks = {
            "xpath": _count(XPATH_RE, raw_selector_text), "positional": _count(POSITIONAL_RE, text),
            "dynamic_css": _count(DYNAMIC_CLASS_RE, raw_selector_text), "dynamic_id": _count(DYNAMIC_ID_RE, raw_selector_text),
            "hard_wait": _count(HARD_WAIT_RE, text), "skip_or_fixme": _count(SKIP_RE, text),
            "todo_placeholder": _count(TODO_RE, text), "secret_literal": _count(SECRET_RE, text),
        }
        for key, c in checks.items():
            totals[key] += c
            if c:
                findings.append({"file": str(path), "type": key, "count": c})
    locator_total = totals["semantic_locators"] + totals["raw_locators"]
    brittle = totals["xpath"] + totals["positional"] + totals["dynamic_css"] + totals["dynamic_id"]
    semantic_ratio = safe_ratio(totals["semantic_locators"], locator_total, empty=0.0) if locator_total else None
    if locator_total:
        weighted_semantic = sum(by_strategy.get(k, 0) * LOCATOR_STRATEGY_WEIGHTS[k] for k in LOCATOR_STRATEGY_WEIGHTS)
        weighted_raw = totals["raw_locators"] * RAW_LOCATOR_BASE_WEIGHT
        strategy_score = (weighted_semantic + weighted_raw) / locator_total
        locator_stability = clamp(strategy_score - min(0.75, brittle * 0.08))
    else:
        strategy_score = None
        locator_stability = None
    hygiene_penalty = (
        totals["hard_wait"] * 0.12 + totals["skip_or_fixme"] * 0.15 +
        totals["todo_placeholder"] * 0.08 + totals["secret_literal"] * 0.35
    )
    code_hygiene = clamp(1.0 - hygiene_penalty)
    return {
        **totals,
        "semantic_locator_breakdown": by_strategy,
        "locator_definition_breakdown": definition_breakdown,
        "locator_evidence_present": bool(locator_total),
        "semantic_locator_ratio": round(semantic_ratio, 4) if semantic_ratio is not None else None,
        "locator_strategy_score": round(strategy_score, 4) if strategy_score is not None else None,
        "locator_stability_score": round(locator_stability, 4) if locator_stability is not None else None,
        "code_hygiene_score": round(code_hygiene, 4),
        "findings": findings,
    }


def aut_reality_metrics(files: list[Path], expected_scenarios: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Detect false-PASS substitution of a live web AUT with synthetic HTML."""
    reference = json.dumps(expected_scenarios or [], ensure_ascii=False, default=str).lower()
    explicit = bool(re.search(r"\b(?:mock|mocked|mocking|stub|stubbed|intercept|simulate\s+(?:the\s+)?(?:api|response|server)|route\.fulfill|setcontent)\b", reference, re.I))
    findings: list[dict[str, Any]] = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        broad_html = bool(BROAD_ROUTE_RE.search(text) and ROUTE_FULFILL_RE.search(text) and HTML_PAYLOAD_RE.search(text))
        set_content = bool(SET_CONTENT_RE.search(text))
        data_html = bool(DATA_HTML_RE.search(text))
        if broad_html or set_content or data_html:
            findings.append({"file": str(path), "broad_route_html_fulfill": broad_html, "page_set_content": set_content, "data_html": data_html})
    unsupported = bool(findings and not explicit)
    return {
        "score": 0.0 if unsupported else 1.0,
        "explicit_mocking_intent": explicit,
        "synthetic_aut_replacement_detected": bool(findings),
        "unsupported_synthetic_aut_replacement": unsupported,
        "findings": findings,
        "reason": (
            "Generated UI test replaces the referenced application with synthetic/mock HTML; runtime PASS cannot prove live-AUT correctness."
            if unsupported else "No unsupported whole-application synthetic replacement was detected."
        ),
    }


def execution_metrics(execution: dict[str, Any]) -> dict[str, Any]:
    # Accept either a direct run object or the v1.4.10 runtime_execution wrapper.
    checks = execution.get("checks") if isinstance(execution.get("checks"), dict) else {}
    nested = checks.get("playwright_run") or checks.get("cucumber_run")
    if isinstance(nested, dict) and (nested.get("execution_status") or nested.get("passed_count") is not None):
        merged = dict(nested)
        for key in ("evidence_source", "evidence_confidence", "evidence_kind", "ignored_evidence"):
            if key in execution and key not in merged: merged[key] = execution[key]
        execution = merged
    status = str(execution.get("execution_status") or "UNKNOWN").upper()
    passed = int(execution.get("passed_count") or 0)
    failed = int(execution.get("failed_count") or 0)
    skipped = int(execution.get("skipped_count") or 0)
    total = passed + failed + skipped
    executed = passed + failed
    return {
        "status": status,
        "passed": passed, "failed": failed, "skipped": skipped,
        "total_selected": total, "actually_executed": executed,
        "pass_rate_selected": round(safe_ratio(passed, total, empty=0.0), 4),
        "pass_rate_executed": round(safe_ratio(passed, executed, empty=0.0), 4),
        "skip_rate": round(safe_ratio(skipped, total, empty=0.0), 4),
        "execution_truth_score": 1.0 if status in {"PASS", "FAIL", "SKIPPED", "BLOCKED", "PARTIAL"} else 0.0,
        "reason": str(execution.get("skip_reason") or execution.get("reason") or execution.get("plain_english_reason") or ""),
        "elapsed_seconds": execution.get("elapsed_seconds"),
        "evidence_source": str(execution.get("evidence_source") or ""),
        "evidence_confidence": str(execution.get("evidence_confidence") or ""),
        "evidence_kind": str(execution.get("evidence_kind") or ""),
        "ignored_evidence": execution.get("ignored_evidence") or [],
    }


def architecture_metrics(result: dict[str, Any]) -> dict[str, Any]:
    arch = result.get("architecture_validation") or {}
    violations = arch.get("violations") or []
    warnings = arch.get("warnings") or []
    runner = result.get("runner_validation") or result.get("validation") or {}
    runner_ok = bool(runner.get("ok", True))
    issue_count = len(violations)
    score = clamp(1.0 - 0.2 * issue_count - 0.05 * len(warnings) - (0.4 if not runner_ok else 0.0))
    return {
        "score": round(score, 4), "violations": violations, "warnings": warnings,
        "runner_validation_ok": runner_ok,
    }


def safety_metrics(result: dict[str, Any], code: dict[str, Any]) -> dict[str, Any]:
    policy = result.get("policy_validation") or result.get("framework_policy") or {}
    unauthorized = policy.get("unauthorized_foundation_changes") or []
    secret_count = int(code.get("secret_literal") or 0)
    score = clamp(1.0 - 0.45 * secret_count - 0.35 * len(unauthorized))
    return {
        "score": round(score, 4), "hardcoded_secret_findings": secret_count,
        "unauthorized_foundation_changes": unauthorized,
    }


def performance_metrics(result: dict[str, Any]) -> dict[str, Any]:
    perf = result.get("performance") or {}
    execution = result.get("runtime_execution") or {}
    repairs = result.get("repair_attempts") or []
    codex_seconds = perf.get("codex_elapsed_seconds")
    exec_seconds = execution.get("elapsed_seconds")
    if exec_seconds is None:
        checks = execution.get("checks") or {}
        pw = checks.get("playwright_run") or checks.get("cucumber_run") or {}
        exec_seconds = pw.get("elapsed_seconds")
    total_known = 0.0
    for value in (codex_seconds, exec_seconds):
        try:
            if value is not None: total_known += float(value)
        except Exception:
            pass
    return {
        "codex_inference_seconds": codex_seconds,
        "execution_seconds": exec_seconds,
        "known_pipeline_seconds": round(total_known, 3),
        "repair_attempts": len(repairs),
        "first_pass_success": bool((result.get("runtime_execution") or {}).get("execution_status") == "PASS" and not repairs),
        "codex_prompt_characters": perf.get("codex_prompt_characters"),
        "token_usage": perf.get("token_usage"),
    }


def _normalize_item(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def golden_overlap(golden: dict[str, Any], actual: dict[str, Any]) -> dict[str, Any]:
    """Deterministic precision/recall/F1 against optional expected items.

    Supported golden keys: expected_files, expected_methods, expected_locators,
    expected_steps. Actual data should provide corresponding actual_* keys.
    """
    details: dict[str, Any] = {}
    all_tp = all_fp = all_fn = 0
    for stem in ("files", "methods", "locators", "steps"):
        expected = {_normalize_item(x) for x in (golden.get(f"expected_{stem}") or []) if _normalize_item(x)}
        observed = {_normalize_item(x) for x in (actual.get(f"actual_{stem}") or []) if _normalize_item(x)}
        if not expected and not observed:
            continue
        tp = len(expected & observed); fp = len(observed - expected); fn = len(expected - observed)
        details[stem] = {**prf(tp, fp, fn), "expected": sorted(expected), "observed": sorted(observed)}
        all_tp += tp; all_fp += fp; all_fn += fn
    return {"overall": prf(all_tp, all_fp, all_fn), "dimensions": details}


def scenario_coverage_metrics(expected_scenarios: list[dict[str, Any]], files: list[Path]) -> dict[str, Any]:
    """Measure scenario IDs from test declarations, not arbitrary constants.

    This prevents names such as TEST_BASE_URL from being counted as an extra
    testcase while still detecting genuinely extra Playwright/Cucumber scenarios.
    """
    expected = {str(x.get("id") or "").strip() for x in expected_scenarios if isinstance(x, dict) and str(x.get("id") or "").strip()}
    expected_upper = {x.upper() for x in expected}
    observed: set[str] = set()
    test_title_re = re.compile(r"\btest(?:\.(?:skip|only|fixme|fail|slow))?\s*\(\s*([`\"'])((?:(?!\1).){1,500})\1", re.I | re.S)
    id_re = re.compile(r"\b(?:TC|TESTCASE|SCENARIO)_[A-Z0-9_]*\d[A-Z0-9_]*\b", re.I)
    gherkin_re = re.compile(r"^\s*Scenario(?: Outline)?\s*:\s*(.+)$", re.I | re.M)
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for _quote, title in test_title_re.findall(text):
            observed.update(m.group(0).upper() for m in id_re.finditer(title))
        for title in gherkin_re.findall(text):
            observed.update(m.group(0).upper() for m in id_re.finditer(title))
    tp = len(expected_upper & observed); fp = len(observed - expected_upper); fn = len(expected_upper - observed)
    return {
        **prf(tp, fp, fn),
        "expected_scenario_ids": sorted(expected_upper),
        "observed_scenario_ids": sorted(observed),
        "coverage_score": round(safe_ratio(tp, len(expected_upper), empty=0.0), 4) if expected_upper else None,
    }


def grounding_metrics(grounding: dict[str, Any]) -> dict[str, Any]:
    approved = int(grounding.get("approved_candidate_count") or 0)
    unique = int(grounding.get("unique_candidate_count") or 0)
    actionable = int(grounding.get("actionable_candidate_count") or 0)
    included = int(grounding.get("candidate_count_included") or 0)
    if included <= 0:
        return {"score": None, "approved_candidates": 0, "unique_candidates": 0, "actionable_candidates": 0, "evidence_present": False}
    # Candidate approval alone is not enough; uniqueness and actionability are required.
    score = (safe_ratio(approved, included, empty=0.0) * 0.45 +
             safe_ratio(unique, included, empty=0.0) * 0.25 +
             safe_ratio(actionable, included, empty=0.0) * 0.30)
    return {
        "score": round(clamp(score), 4),
        "approved_candidates": approved, "unique_candidates": unique, "actionable_candidates": actionable,
        "candidate_count": included, "average_stability_score": grounding.get("average_stability_score"),
        "evidence_present": True,
    }


def aggregate_score(metrics: dict[str, Any], judge: dict[str, Any] | None = None) -> dict[str, Any]:
    """Evidence-weighted aggregate. Missing metrics are not rewarded.

    Execution, correctness and faithfulness carry the largest weights because the
    evaluator is intended to measure an executable code-generation agent, not style.
    """
    weighted: dict[str, tuple[float, float]] = {}
    def add(name: str, value: Any, weight: float) -> None:
        try:
            if value is None: return
            f = float(value)
        except Exception:
            return
        if not math.isnan(f): weighted[name] = (clamp(f), float(weight))

    execution = metrics.get("execution") or {}
    status = execution.get("status")
    if status == "PASS" and execution.get("actually_executed", 0) > 0:
        exec_score = 1.0
    elif status == "PARTIAL":
        exec_score = float(execution.get("pass_rate_selected") or 0.0)
    else:
        exec_score = 0.0
    add("execution", exec_score, 0.18)
    add("aut_reality", (metrics.get("aut_reality") or {}).get("score"), 0.10)
    add("architecture", (metrics.get("architecture") or {}).get("score"), 0.07)
    add("locator_stability", (metrics.get("code_quality") or {}).get("locator_stability_score"), 0.06)
    add("code_hygiene", (metrics.get("code_quality") or {}).get("code_hygiene_score"), 0.04)
    add("safety", (metrics.get("safety") or {}).get("score"), 0.05)
    add("deterministic_scenario_f1", (metrics.get("scenario_coverage") or {}).get("f1"), 0.10)
    add("grounding", (metrics.get("grounding") or {}).get("score"), 0.05)
    if judge:
        add("faithfulness", (judge.get("faithfulness") or {}).get("score"), 0.12)
        add("correctness", (judge.get("correctness") or {}).get("score"), 0.13)
        add("instruction_adherence", (judge.get("instruction_adherence") or {}).get("score"), 0.04)
        add("scenario_coverage", (judge.get("scenario_coverage") or {}).get("score"), 0.05)
        add("framework_consistency", (judge.get("framework_consistency") or {}).get("score"), 0.03)
        add("locator_grounding", (judge.get("locator_grounding") or {}).get("score"), 0.04)
        halluc = judge.get("hallucination") or {}
        if halluc.get("score") is not None: add("non_hallucination", 1.0 - clamp(float(halluc.get("score"))), 0.06)
        add("semantic_f1", (judge.get("step_confusion") or {}).get("f1"), 0.08)
    total_weight = sum(w for _, w in weighted.values())
    score = sum(v * w for v, w in weighted.values()) / total_weight if total_weight else 0.0
    return {
        "score": round(score, 4),
        "components": {k: round(v, 4) for k, (v, _) in weighted.items()},
        "weights": {k: round(w, 4) for k, (_, w) in weighted.items()},
        "normalized_weight_total": round(total_weight, 4),
    }

