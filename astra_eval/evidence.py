from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

VALID_EXECUTION_STATUSES = {"PASS", "FAIL", "SKIPPED", "BLOCKED", "PARTIAL"}


def load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def infer_codegen_root(handoff_path: Path, default_root: Path) -> Path:
    """Infer the Codegen root from artifacts/handoffs/<feature>-generation-handoff.json."""
    try:
        if handoff_path.parent.name.lower() == "handoffs" and handoff_path.parent.parent.name.lower() == "artifacts":
            candidate = handoff_path.parent.parent.parent
            if candidate.exists():
                return candidate.resolve()
    except Exception:
        pass
    return default_root.resolve()


def _compact_step(step: Any) -> dict[str, Any]:
    if isinstance(step, str):
        return {"target": step}
    if not isinstance(step, dict):
        return {"target": str(step)}
    return {
        k: step.get(k)
        for k in ("action", "target", "expected", "page", "gherkin_keyword")
        if step.get(k) not in (None, "", [], {})
    }


def compact_scenarios(data: dict[str, Any]) -> list[dict[str, Any]]:
    scenarios = data.get("scenarios") or []
    out: list[dict[str, Any]] = []
    for item in scenarios:
        if not isinstance(item, dict):
            continue
        out.append({
            "id": item.get("id") or item.get("scenario_id"),
            "title": item.get("title") or item.get("scenario_title"),
            "preconditions": item.get("preconditions") or [],
            "steps": [_compact_step(s) for s in (item.get("steps") or [])],
            "expected_result": item.get("expected_result") or item.get("expected"),
        })
    return out


def discover_normalized_scenarios(codegen_root: Path, feature: str) -> tuple[Path | None, list[dict[str, Any]]]:
    feature = str(feature or "").strip()
    candidates = [
        codegen_root / "testcases" / "module2_uploaded" / feature / f"{feature}.scenarios.json",
        codegen_root / "testcases" / "module2_uploaded" / feature / f"{feature}.scenarios.md",
    ]
    for p in (codegen_root / "testcases").glob(f"**/{feature}.scenarios.json") if (codegen_root / "testcases").exists() else []:
        if p not in candidates:
            candidates.append(p)
    for path in candidates:
        if not path.exists():
            continue
        if path.suffix.lower() == ".json":
            try:
                scenarios = compact_scenarios(load_json(path))
                if scenarios:
                    return path.resolve(), scenarios
            except Exception:
                continue
    return None, []


def compact_plan_scenarios(result: dict[str, Any]) -> list[dict[str, Any]]:
    plan = result.get("architecture_plan") or {}
    raw = plan.get("scenarios") or plan.get("scenario_plans") or []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        out.append({
            "id": item.get("id") or item.get("scenario_id"),
            "title": item.get("title") or item.get("scenario_title"),
            "steps": [_compact_step(s) for s in (item.get("steps") or [])],
        })
    return out


def discover_walkthrough(codegen_root: Path, feature: str) -> tuple[Path | None, dict[str, Any]]:
    candidates = [
        codegen_root / "testcases" / "module2_uploaded" / feature / f"{feature}.walkthrough.scenarios.json",
        codegen_root / ".qa-cache" / "functional_walkthrough" / feature / "latest.json",
    ]
    for path in candidates:
        if path.exists():
            try:
                data = load_json(path)
                if data:
                    return path.resolve(), data
            except Exception:
                continue
    return None, {}


def compact_grounding_evidence(data: dict[str, Any], *, max_candidates_per_step: int = 4) -> dict[str, Any]:
    scenarios = data.get("scenarios") or []
    compact: list[dict[str, Any]] = []
    approved = unique = actionable = 0
    scores: list[float] = []
    for scenario in scenarios:
        if not isinstance(scenario, dict):
            continue
        steps_out: list[dict[str, Any]] = []
        for step in scenario.get("steps") or []:
            if not isinstance(step, dict):
                continue
            walkthrough = step.get("walkthrough") if isinstance(step.get("walkthrough"), dict) else step
            vals = walkthrough.get("locator_validation") or []
            kept: list[dict[str, Any]] = []
            for cand in vals:
                if not isinstance(cand, dict):
                    continue
                if cand.get("approved"):
                    approved += 1
                if int(cand.get("count") or 0) == 1:
                    unique += 1
                if cand.get("actionable") is True:
                    actionable += 1
                try:
                    scores.append(float(cand.get("stability_score")))
                except Exception:
                    pass
                if len(kept) < max_candidates_per_step:
                    kept.append({k: cand.get(k) for k in (
                        "strategy", "value", "scope_value", "frame_selector", "stability_score",
                        "count", "matches_selected", "visible", "enabled", "actionable", "approved",
                        "durable_expression",
                    ) if cand.get(k) not in (None, "")})
            if kept:
                steps_out.append({
                    "step_index": walkthrough.get("step_index"),
                    "original_step": walkthrough.get("original_step") or step.get("target"),
                    "status": walkthrough.get("status"),
                    "candidates": kept,
                })
        if steps_out:
            compact.append({
                "scenario_id": scenario.get("id") or scenario.get("scenario_id"),
                "title": scenario.get("title"),
                "steps": steps_out,
            })
    total_candidates = sum(len(s["candidates"]) for sc in compact for s in sc["steps"])
    return {
        "scenario_evidence": compact,
        "approved_candidate_count": approved,
        "unique_candidate_count": unique,
        "actionable_candidate_count": actionable,
        "candidate_count_included": total_candidates,
        "average_stability_score": round(sum(scores) / len(scores), 2) if scores else None,
    }


def _argv(data: dict[str, Any]) -> list[str]:
    config = data.get("config") if isinstance(data.get("config"), dict) else {}
    return [str(x) for x in (config.get("argv") or [])]


def _is_list_only(data: dict[str, Any]) -> bool:
    return "--list" in _argv(data)


def _feature_matches_report(data: dict[str, Any], feature: str) -> bool:
    token = str(feature or "").lower()
    if not token:
        return True
    argv_text = " ".join(_argv(data)).lower()
    if token in argv_text:
        return True
    def walk(suites: list[Any]) -> bool:
        for suite in suites:
            if not isinstance(suite, dict):
                continue
            if token in str(suite.get("file") or "").lower() or token in str(suite.get("title") or "").lower():
                return True
            if walk(suite.get("suites") or []):
                return True
        return False
    return walk(data.get("suites") or [])


def parse_playwright_json(data: dict[str, Any]) -> dict[str, Any]:
    counts = {"passed": 0, "failed": 0, "skipped": 0, "flaky": 0}
    reasons: list[str] = []
    durations_ms = 0
    def walk(suites: list[Any]) -> None:
        nonlocal durations_ms
        for suite in suites:
            if not isinstance(suite, dict):
                continue
            for spec in suite.get("specs") or []:
                if not isinstance(spec, dict):
                    continue
                for test in spec.get("tests") or []:
                    if not isinstance(test, dict):
                        continue
                    results = test.get("results") or []
                    if results:
                        final = results[-1] if isinstance(results[-1], dict) else {}
                        status = str(final.get("status") or "")
                        try: durations_ms += int(final.get("duration") or 0)
                        except Exception: pass
                        for err in final.get("errors") or []:
                            if isinstance(err, dict) and err.get("message"):
                                reasons.append(str(err.get("message")))
                    else:
                        status = str(test.get("status") or "")
                    if status == "passed": counts["passed"] += 1
                    elif status in {"failed", "timedOut", "interrupted"}: counts["failed"] += 1
                    elif status == "skipped" or str(test.get("status")) == "skipped": counts["skipped"] += 1
                    annotations = test.get("annotations") or []
                    for ann in annotations:
                        if isinstance(ann, dict) and ann.get("description"):
                            reasons.append(str(ann.get("description")))
            walk(suite.get("suites") or [])
    walk(data.get("suites") or [])
    total = counts["passed"] + counts["failed"] + counts["skipped"]
    if counts["failed"]:
        status = "FAIL"
    elif counts["passed"] and counts["skipped"]:
        status = "PARTIAL"
    elif counts["passed"]:
        status = "PASS"
    elif counts["skipped"]:
        status = "SKIPPED"
    else:
        status = "UNKNOWN"
    return {
        "execution_status": status,
        "passed_count": counts["passed"],
        "failed_count": counts["failed"],
        "skipped_count": counts["skipped"],
        "executed_count": counts["passed"] + counts["failed"],
        "total_count": total,
        "elapsed_seconds": round(durations_ms / 1000.0, 3) if durations_ms else None,
        "reason": reasons[0][:1200] if reasons else "",
    }


def _nested_handoff_execution(result: dict[str, Any]) -> dict[str, Any]:
    runtime = result.get("runtime_execution") or {}
    if not isinstance(runtime, dict):
        return {}
    # v1.4.10 stores the authoritative execution under checks.playwright_run/cucumber_run.
    checks = runtime.get("checks") if isinstance(runtime.get("checks"), dict) else {}
    for key in ("playwright_run", "cucumber_run"):
        item = checks.get(key)
        if isinstance(item, dict) and (item.get("execution_status") or item.get("passed_count") is not None):
            return dict(item)
    if runtime.get("execution_status") or runtime.get("passed_count") is not None:
        return dict(runtime)
    return {}


def resolve_execution_evidence(result: dict[str, Any], framework: Path, feature: str) -> dict[str, Any]:
    """Resolve truthful execution, rejecting discovery-only --list reports.

    Precedence is intentionally based on semantic authority, not file recency:
    1. generation handoff live-run object
    2. .astraheal/runtime/last-generated-playwright-results.json
    3. normal reports/results.json only when it is NOT a --list report
    """
    ignored: list[dict[str, Any]] = []
    handoff = _nested_handoff_execution(result)
    # Audit the conventional report file even when the handoff is authoritative,
    # because Playwright --list can overwrite reports/results.json with five
    # "skipped" discovery entries. That file must never supersede a real run.
    conventional = framework / "reports" / "results.json"
    if conventional.exists():
        try:
            conventional_data = load_json(conventional)
            if _feature_matches_report(conventional_data, feature) and _is_list_only(conventional_data):
                ignored.append({"path": str(conventional.resolve()), "reason": "playwright_--list_is_discovery_not_execution", "argv": _argv(conventional_data)})
        except Exception:
            pass
    if handoff:
        total = int(handoff.get("passed_count") or 0) + int(handoff.get("failed_count") or 0) + int(handoff.get("skipped_count") or 0)
        status = str(handoff.get("execution_status") or "UNKNOWN").upper()
        if status in VALID_EXECUTION_STATUSES and total > 0:
            return {
                **handoff,
                "evidence_source": "generation_handoff.runtime_execution.checks",
                "evidence_confidence": "HIGH",
                "evidence_kind": "live_execution",
                "ignored_evidence": ignored,
            }

    candidates = [
        framework / ".astraheal" / "runtime" / "last-generated-playwright-results.json",
        framework / "reports" / "results.json",
    ]
    for path in candidates:
        if not path.exists():
            continue
        try:
            data = load_json(path)
        except Exception as exc:
            ignored.append({"path": str(path), "reason": f"invalid_json: {exc}"})
            continue
        if not _feature_matches_report(data, feature):
            ignored.append({"path": str(path), "reason": "report_does_not_match_requested_feature"})
            continue
        if _is_list_only(data):
            ignored.append({"path": str(path), "reason": "playwright_--list_is_discovery_not_execution", "argv": _argv(data)})
            continue
        parsed = parse_playwright_json(data)
        if parsed.get("total_count", 0) > 0:
            return {
                **parsed,
                "evidence_source": str(path.resolve()),
                "evidence_confidence": "HIGH" if ".astraheal" in str(path) else "MEDIUM",
                "evidence_kind": "live_execution_json",
                "evidence_argv": _argv(data),
                "ignored_evidence": ignored,
            }
    return {
        **handoff,
        "execution_status": str(handoff.get("execution_status") or "UNKNOWN").upper() if handoff else "UNKNOWN",
        "passed_count": int(handoff.get("passed_count") or 0) if handoff else 0,
        "failed_count": int(handoff.get("failed_count") or 0) if handoff else 0,
        "skipped_count": int(handoff.get("skipped_count") or 0) if handoff else 0,
        "evidence_source": "none",
        "evidence_confidence": "NONE",
        "evidence_kind": "unresolved",
        "ignored_evidence": ignored,
    }


def resolve_relative_imports(seed_files: list[Path], framework: Path, *, max_files: int = 30) -> list[Path]:
    """Recursively include local TypeScript dependencies used by generated files."""
    import_re = re.compile(r"(?:import|export)\s+(?:type\s+)?(?:[^;]*?\s+from\s+)?[\"']([^\"']+)[\"']")
    suffixes = (".ts", ".tsx", ".js", ".mjs", ".cjs")
    seen = {p.resolve() for p in seed_files if p.exists()}
    queue = list(seen)
    while queue and len(seen) < max_files:
        current = queue.pop(0)
        try:
            text = current.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for module in import_re.findall(text):
            if not module.startswith("."):
                continue
            base = (current.parent / module)
            variants = [base] + [Path(str(base) + s) for s in suffixes] + [base / ("index" + s) for s in suffixes]
            target = next((p.resolve() for p in variants if p.exists() and p.is_file()), None)
            if target and target not in seen:
                try:
                    target.relative_to(framework.resolve())
                except Exception:
                    continue
                seen.add(target); queue.append(target)
                if len(seen) >= max_files:
                    break
    return sorted(seen)
