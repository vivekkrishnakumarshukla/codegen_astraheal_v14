from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from astra_cli.contracts import unwrap
from .codex_judge import judge as codex_judge
from .evidence import (
    compact_grounding_evidence, compact_plan_scenarios, discover_normalized_scenarios,
    discover_walkthrough, infer_codegen_root, resolve_execution_evidence, resolve_relative_imports,
)
from .metrics import (
    aggregate_score, architecture_metrics, aut_reality_metrics, execution_metrics, golden_overlap, grounding_metrics,
    performance_metrics, safety_metrics, scan_code_quality, scenario_coverage_metrics,
)
from .reporting import write_reports
from .standard_adapters import availability, deepeval_note, ragas_note, run_deepeval, run_ragas

ROOT = Path(__file__).resolve().parents[1]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object: {path}")
    return data


def _find_handoff(feature: str, explicit: str = "") -> Path:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"Evaluation handoff does not exist: {p}")
        return p
    p = ROOT / "artifacts" / "handoffs" / f"{feature}-generation-handoff.json"
    if p.exists():
        return p
    candidates = sorted((ROOT / "artifacts" / "handoffs").glob("*-generation-handoff.json"), key=lambda x: x.stat().st_mtime, reverse=True)
    if feature:
        for item in candidates:
            if feature.lower() in item.name.lower():
                return item
    if candidates:
        return candidates[0]
    raise FileNotFoundError("No generation handoff found. Run Codegen generation first or pass --handoff.")


def _walk_result(payload: dict[str, Any]) -> dict[str, Any]:
    cur = unwrap(payload)
    for _ in range(6):
        if not isinstance(cur, dict):
            break
        if any(k in cur for k in ("runtime_execution", "changed_files", "attempted_changed_files", "architecture_plan")):
            return cur
        nxt = next((cur.get(k) for k in ("payload", "result", "data") if isinstance(cur.get(k), dict)), None)
        if nxt is None:
            break
        cur = nxt
    return cur if isinstance(cur, dict) else {}


def _changed_paths(result: dict[str, Any], framework: Path) -> list[Path]:
    rels = result.get("changed_files") or result.get("attempted_changed_files") or result.get("source_files") or []
    paths: list[Path] = []
    for rel in rels:
        p = Path(str(rel))
        if not p.is_absolute():
            p = framework / p
        if p.suffix.lower() in {".ts", ".tsx", ".js", ".mjs", ".cjs", ".feature"} and p.exists():
            paths.append(p.resolve())
    return sorted(set(paths))


def _read_files(paths: list[Path], *, limit: int = 80000, relative_to: Path | None = None) -> str:
    out: list[str] = []
    used = 0
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        display = path
        if relative_to:
            try:
                display = path.relative_to(relative_to)
            except Exception:
                pass
        chunk = f"\n===== FILE: {display} =====\n{text}\n"
        remaining = limit - used
        if remaining <= 0:
            break
        out.append(chunk[:remaining])
        used += min(len(chunk), remaining)
    return "".join(out)


def _source_text(source: str) -> str:
    if not source:
        return ""
    p = Path(source).expanduser().resolve()
    if not p.exists():
        return ""
    if p.suffix.lower() in {".txt", ".md", ".feature", ".csv", ".json"}:
        return p.read_text(encoding="utf-8", errors="replace")[:30000]
    return ""


def _reference_text(*, result: dict[str, Any], source: str, normalized_path: Path | None, scenarios: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    explicit = _source_text(source)
    if explicit:
        parts.append("ORIGINAL USER SOURCE:\n" + explicit)
    if scenarios:
        label = f"AUTHORITATIVE NORMALIZED TESTCASE ({normalized_path})" if normalized_path else "AUTHORITATIVE COMPACT TESTCASE INTENT"
        parts.append(label + ":\n" + json.dumps({"scenario_count": len(scenarios), "scenarios": scenarios}, indent=2, ensure_ascii=False, default=str))
    else:
        compact = compact_plan_scenarios(result)
        if compact:
            parts.append("COMPACT TESTCASE INTENT FROM GENERATION PLAN:\n" + json.dumps({"scenario_count": len(compact), "scenarios": compact}, indent=2, ensure_ascii=False, default=str))
    plan = result.get("architecture_plan") or {}
    naming = plan.get("generation_naming") or (result.get("architecture_validation") or {}).get("generation_naming") or {}
    if naming:
        parts.append("NAMING CONTRACT:\n" + json.dumps(naming, indent=2, default=str))
    return "\n\n".join(parts) or "No explicit normalized testcase was available; evaluate only what can be supported by the generation plan and runtime evidence."


def _compact_architecture_context(result: dict[str, Any]) -> dict[str, Any]:
    plan = result.get("architecture_plan") or {}
    profile = result.get("architecture_profile") or {}
    return {
        "framework_family": plan.get("framework_family") or profile.get("family"),
        "framework_flavor": plan.get("framework_flavor") or profile.get("framework_flavor"),
        "runner_mode": plan.get("runner_mode") or profile.get("runner_mode"),
        "module": plan.get("module") or profile.get("module"),
        "framework_contract": plan.get("framework_contract"),
        "foundation_change_policy": plan.get("foundation_change_policy"),
        "rules_applied": plan.get("rules_applied"),
    }


def _framework_context(*, result: dict[str, Any], framework: Path, changed: list[Path], dependencies: list[Path], grounding_path: Path | None, grounding: dict[str, Any], execution: dict[str, Any]) -> str:
    reused = [p for p in dependencies if p not in set(changed)]
    payload = {
        "architecture": _compact_architecture_context(result),
        "runtime_execution": {
            "status": execution.get("execution_status"),
            "passed": execution.get("passed_count"),
            "failed": execution.get("failed_count"),
            "skipped": execution.get("skipped_count"),
            "reason": execution.get("reason"),
            "evidence_source": execution.get("evidence_source"),
            "evidence_confidence": execution.get("evidence_confidence"),
        },
        "browser_grounding": {
            "source": str(grounding_path) if grounding_path else "",
            **grounding,
        },
        "reused_dependency_files": [str(p.relative_to(framework)) if p.is_relative_to(framework) else str(p) for p in reused],
    }
    text = json.dumps(payload, indent=2, ensure_ascii=False, default=str)
    if reused:
        text += "\n\nREUSED FRAMEWORK IMPLEMENTATION ACTUALLY IMPORTED BY GENERATED CODE:\n" + _read_files(reused, limit=40000, relative_to=framework)
    return text[:70000]


def _extract_actual_for_golden(result: dict[str, Any], files: list[Path]) -> dict[str, Any]:
    actual_files = [p.name for p in files]
    methods: set[str] = set()
    locators: set[str] = set()
    steps: set[str] = set()
    method_re = re.compile(r"\b(?:async\s+)?([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{")
    locator_re = re.compile(r"\b(getBy(?:Role|TestId|Label|Text|Placeholder|AltText|Title)|locator)\s*\(")
    locator_def_re = re.compile(r"strategy\s*:\s*['\"]([^'\"]+)['\"]", re.I)
    step_re = re.compile(r"\btest\.step\s*\(\s*[`\"']([^`\"']+)")
    for p in files:
        text = p.read_text(encoding="utf-8", errors="replace")
        methods.update(m.group(1) for m in method_re.finditer(text) if m.group(1) not in {"if", "for", "while", "switch"})
        locators.update(m.group(1) for m in locator_re.finditer(text))
        locators.update(f"strategy:{m.group(1).lower()}" for m in locator_def_re.finditer(text))
        steps.update(m.group(1) for m in step_re.finditer(text))
    return {"actual_files": actual_files, "actual_methods": sorted(methods), "actual_locators": sorted(locators), "actual_steps": sorted(steps)}


def _locator_evidence_files(changed: list[Path], dependencies: list[Path], framework: Path) -> list[Path]:
    """Select feature-owned locator evidence without scoring shared locator engines.

    Locator repositories are often imported by page objects and therefore are not
    present in changed_files. Utility engines such as SmartLocator/locatorFactory
    are deliberately excluded because their internal fallback selectors should not
    be attributed to this feature's locator quality.
    """
    out: set[Path] = set()
    for path in [*changed, *dependencies]:
        if not path.exists() or not path.is_file():
            continue
        rel = str(path.relative_to(framework)).replace("\\", "/") if path.is_relative_to(framework) else str(path).replace("\\", "/")
        low = rel.lower()
        name = path.name.lower()
        is_repo = (
            "/pageobjects/" in f"/{low}" or "/locators/" in f"/{low}" or "/selectors/" in f"/{low}"
            or ".objects." in name or ".locators." in name or ".selectors." in name
        )
        is_generated_ui_file = path in changed and path.suffix.lower() in {".ts", ".tsx", ".js"}
        if is_repo or is_generated_ui_file:
            out.add(path.resolve())
    return sorted(out)


def _merge_locator_quality(base: dict[str, Any], locator_scan: dict[str, Any], locator_files: list[Path], framework: Path) -> dict[str, Any]:
    merged = dict(base)
    locator_keys = {
        "semantic_locators", "raw_locators", "locator_definitions", "xpath", "positional",
        "dynamic_css", "dynamic_id", "semantic_locator_breakdown", "locator_definition_breakdown",
        "locator_evidence_present", "semantic_locator_ratio", "locator_strategy_score", "locator_stability_score",
    }
    for key in locator_keys:
        if key in locator_scan:
            merged[key] = locator_scan[key]
    merged["locator_files_scanned"] = [
        str(p.relative_to(framework)).replace("\\", "/") if p.is_relative_to(framework) else str(p) for p in locator_files
    ]
    merged["locator_file_count"] = len(locator_files)
    return merged


def _agent_health(root: Path) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    proc = subprocess.run([sys.executable, "-m", "compileall", "-q", str(root / "astra_cli"), str(root / "qa_pipeline"), str(ROOT / "astra_eval")], capture_output=True, text=True)
    checks["python_compile"] = {"ok": proc.returncode == 0, "stderr": proc.stderr[-1200:]}
    required = ["setup.cmd", "configure.cmd", "generate.cmd", "rollback.cmd", "evaluation.cmd"]
    checks["stable_wrappers"] = {"ok": all((root / "scripts" / x).exists() for x in required), "required": required}
    return {"ok": all(bool(x.get("ok")) for x in checks.values()), "checks": checks}


def evaluate(*, framework: str, feature: str, handoff: str = "", source: str = "", golden: str = "", judge: str = "codex", standards: str = "none", model: str = "", threshold: float = 0.75, fail_on_threshold: bool = False, out_dir: str = "") -> dict[str, Any]:
    framework_path = Path(framework).expanduser().resolve()
    if not framework_path.exists():
        raise FileNotFoundError(f"Framework does not exist: {framework_path}")
    handoff_path = _find_handoff(feature, handoff)
    codegen_root = infer_codegen_root(handoff_path, ROOT)
    payload = _load_json(handoff_path)
    result = _walk_result(payload)
    files = _changed_paths(result, framework_path)
    dependencies = resolve_relative_imports(files, framework_path)

    normalized_path, normalized_scenarios = discover_normalized_scenarios(codegen_root, feature)
    if not normalized_scenarios:
        normalized_scenarios = compact_plan_scenarios(result)
    walkthrough_path, walkthrough_data = discover_walkthrough(codegen_root, feature)
    grounding_evidence = compact_grounding_evidence(walkthrough_data)
    execution_evidence = resolve_execution_evidence(result, framework_path, feature)

    changed_code_quality = scan_code_quality(files)
    locator_files = _locator_evidence_files(files, dependencies, framework_path)
    locator_scan = scan_code_quality(locator_files) if locator_files else {}
    code_quality = _merge_locator_quality(changed_code_quality, locator_scan, locator_files, framework_path) if locator_files else changed_code_quality
    deterministic = {
        "execution": execution_metrics(execution_evidence),
        "aut_reality": aut_reality_metrics(files, normalized_scenarios),
        "architecture": architecture_metrics(result),
        "code_quality": code_quality,
        "safety": safety_metrics(result, code_quality),
        "performance": performance_metrics({**result, "runtime_execution": execution_evidence}),
        "scenario_coverage": scenario_coverage_metrics(normalized_scenarios, files),
        "grounding": grounding_metrics(grounding_evidence),
        "agent_health": _agent_health(codegen_root),
    }
    if golden:
        g = _load_json(Path(golden).expanduser().resolve())
        deterministic["golden_precision_recall_f1"] = golden_overlap(g, _extract_actual_for_golden(result, files))

    reference = _reference_text(result=result, source=source, normalized_path=normalized_path, scenarios=normalized_scenarios)
    generated = _read_files(files, relative_to=framework_path)
    framework_ctx = _framework_context(
        result=result, framework=framework_path, changed=files, dependencies=dependencies,
        grounding_path=walkthrough_path, grounding=grounding_evidence, execution=execution_evidence,
    )

    judge_result: dict[str, Any] = {}
    if judge.lower() == "codex":
        judge_result = codex_judge(
            cwd=framework_path, feature=feature, reference_text=reference,
            generated_text=generated, framework_context=framework_ctx, model=model,
        )
    elif judge.lower() not in {"none", "off", "deterministic"}:
        raise ValueError("--judge must be codex or none. DeepEval/Ragas remain optional adapters and do not replace the default Codex judge.")

    standards_result: dict[str, Any] = {}
    std = str(standards or "none").lower()
    if std in {"deepeval", "both"}:
        standards_result["deepeval"] = run_deepeval(
            user_input=f"Evaluate Codegen feature {feature}", actual_output=generated, expected_output=reference,
            retrieval_context=framework_ctx, model=model,
        )
    if std in {"ragas", "both"}:
        standards_result["ragas"] = run_ragas(
            user_input=f"Evaluate Codegen feature {feature}", actual_output=generated, expected_output=reference,
            retrieval_context=framework_ctx, model=model,
        )
    if std not in {"none", "deepeval", "ragas", "both"}:
        raise ValueError("--standards must be none, deepeval, ragas, or both")

    aggregate = aggregate_score(deterministic, judge_result if judge_result.get("ok") else None)
    hard_blockers: list[str] = []
    if (deterministic.get("aut_reality") or {}).get("unsupported_synthetic_aut_replacement"):
        hard_blockers.append("unsupported_synthetic_aut_replacement")
    passed_threshold = aggregate["score"] >= float(threshold) and not hard_blockers
    report = {
        "schema": "astraheal.codegen-evaluation/v2",
        "generated_at": _now(), "feature": feature, "framework": str(framework_path),
        "codegen_root": str(codegen_root), "handoff": str(handoff_path.resolve()),
        "changed_files_evaluated": [str(p) for p in files],
        "reused_dependency_files_evaluated": [str(p) for p in dependencies if p not in set(files)],
        "reference_evidence": {
            "normalized_testcase": str(normalized_path) if normalized_path else "",
            "normalized_scenario_count": len(normalized_scenarios),
            "walkthrough": str(walkthrough_path) if walkthrough_path else "",
            "execution_source": execution_evidence.get("evidence_source"),
            "execution_confidence": execution_evidence.get("evidence_confidence"),
            "ignored_execution_evidence": execution_evidence.get("ignored_evidence") or [],
            "locator_evidence_files": code_quality.get("locator_files_scanned") or [],
        },
        "metrics": deterministic, "judge": judge_result,
        "aggregate": {**aggregate, "threshold": float(threshold), "passed": passed_threshold, "hard_blockers": hard_blockers},
        "optional_adapters": {"availability": availability(), "deepeval": deepeval_note(), "ragas": ragas_note()},
        "standards_results": standards_result,
        "metric_definitions": {
            "faithfulness": "Higher is better: generated behavior is supported by the authoritative normalized testcase and framework/runtime evidence.",
            "correctness": "Higher is better: generated behavior accurately satisfies the complete normalized testcase intent.",
            "hallucination": "Lower is better: unsupported invented business actions, locators, data assumptions, methods or assertions after considering reused framework code and grounding evidence.",
            "precision": "TP/(TP+FP): required semantic testcase actions/scenarios implemented without unsupported business additions.",
            "recall": "TP/(TP+FN): required semantic testcase actions/scenarios successfully implemented.",
            "f1": "Harmonic mean of precision and recall.",
            "inference": "Codex generation/evaluation latency and authoritative live execution latency where recorded.",
        },
    }
    target = Path(out_dir).expanduser().resolve() if out_dir else ROOT / "artifacts" / "evaluation" / feature
    report["artifacts"] = write_reports(target, report)
    report["exit_code"] = 2 if fail_on_threshold and not passed_threshold else 0
    return report


def print_summary(report: dict[str, Any]) -> int:
    metrics = report.get("metrics") or {}
    judge = report.get("judge") or {}
    aggregate = report.get("aggregate") or {}
    execution = metrics.get("execution") or {}
    cq = metrics.get("code_quality") or {}
    scdet = metrics.get("scenario_coverage") or {}
    print("")
    print("AstraHeal Codegen Evaluation")
    print("----------------------------")
    print(f"Feature       : {report.get('feature')}")
    print(f"Overall score : {aggregate.get('score')} (threshold {aggregate.get('threshold')})")
    print(f"Evaluation    : {'PASS' if aggregate.get('passed') else 'NEEDS IMPROVEMENT'}")
    print(f"Execution     : {execution.get('status')} | {execution.get('passed')} passed, {execution.get('failed')} failed, {execution.get('skipped')} skipped")
    if execution.get("evidence_source"):
        print(f"Exec evidence : {execution.get('evidence_source')} ({execution.get('evidence_confidence') or 'UNKNOWN'})")
    reality = metrics.get("aut_reality") or {}
    if reality.get("unsupported_synthetic_aut_replacement"):
        print("AUT fidelity   : FAIL - generated test replaces the live AUT with synthetic/mock HTML")
    if judge.get("ok"):
        print(f"Faithfulness  : {(judge.get('faithfulness') or {}).get('score')}")
        print(f"Correctness   : {(judge.get('correctness') or {}).get('score')}")
        print(f"Hallucination : {(judge.get('hallucination') or {}).get('score')} (lower is better)")
        sc = judge.get("step_confusion") or {}
        print(f"Precision     : {sc.get('precision')}")
        print(f"Recall        : {sc.get('recall')}")
        print(f"F1            : {sc.get('f1')}")
    else:
        print("Codex judge   : unavailable/skipped; deterministic metrics were still produced")
    if scdet.get("f1") is not None:
        print(f"Scenario PRF  : P={scdet.get('precision')} R={scdet.get('recall')} F1={scdet.get('f1')} ({scdet.get('tp')} TP, {scdet.get('fp')} FP, {scdet.get('fn')} FN)")
    print(f"Locator score : {cq.get('locator_stability_score') if cq.get('locator_stability_score') is not None else 'N/A'}")
    perf = metrics.get("performance") or {}
    print(f"Inference     : {perf.get('codex_inference_seconds')}s generation (when recorded), {perf.get('execution_seconds')}s execution")
    artifacts = report.get("artifacts") or {}
    print(f"HTML report   : {artifacts.get('html')}")
    print(f"JSON report   : {artifacts.get('json')}")
    print(f"CSV metrics   : {artifacts.get('csv')}")
    print("")
    return int(report.get("exit_code") or 0)
