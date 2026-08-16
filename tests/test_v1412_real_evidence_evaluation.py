from __future__ import annotations

import json
from pathlib import Path

from astra_eval.evidence import parse_playwright_json, resolve_execution_evidence
from astra_eval.runner import evaluate
from astra_eval.metrics import scan_code_quality


def test_real_demoqa_attached_project_evidence_is_reconciled_correctly():
    root = Path(__file__).resolve().parents[1]
    fw = root / "generated-playwright"
    handoff = root / "artifacts" / "handoffs" / "demoqasite-generation-handoff.json"
    if not handoff.exists():
        return
    report = evaluate(
        framework=str(fw), feature="demoqasite", handoff=str(handoff), judge="none",
        out_dir=str(root / "artifacts" / "evaluation-test" / "demoqasite"),
    )
    execution = report["metrics"]["execution"]
    assert execution["status"] == "PASS"
    assert execution["passed"] == 5 and execution["failed"] == 0 and execution["skipped"] == 0
    assert execution["evidence_confidence"] == "HIGH"
    assert report["reference_evidence"]["normalized_scenario_count"] == 5
    assert report["metrics"]["scenario_coverage"]["tp"] == 5
    assert report["metrics"]["scenario_coverage"]["fp"] == 0
    assert report["metrics"]["scenario_coverage"]["fn"] == 0
    assert report["metrics"]["scenario_coverage"]["f1"] == 1.0
    # The attached project may contain either a live report or a discovery-only
    # --list report here. The authoritative handoff still wins and must remain HIGH.
    assert report["reference_evidence"]["execution_source"] == "generation_handoff.runtime_execution.checks"
    assert report["metrics"]["code_quality"]["locator_stability_score"] is not None
    assert "pageObjects/DemoqasitePage.objects.ts" in report["reference_evidence"]["locator_evidence_files"]


def test_real_demoqa_locator_repository_is_counted_as_locator_evidence():
    root = Path(__file__).resolve().parents[1]
    fw = root / "generated-playwright"
    files = [
        fw / "pageObjects" / "DemoqasitePage.objects.ts",
        fw / "pages" / "DemoqasitePage.ts",
        fw / "tests" / "generated" / "demoqasite.spec.ts",
    ]
    if not all(p.exists() for p in files):
        return
    out = scan_code_quality(files)
    assert out["locator_evidence_present"] is True
    assert out["locator_definitions"] >= 6
    assert out["semantic_locator_breakdown"]["text"] >= 6
    assert out["locator_strategy_score"] == 0.8
    assert out["locator_stability_score"] == 0.8


def test_playwright_report_is_classified_by_its_actual_command():
    root = Path(__file__).resolve().parents[1]
    fw = root / "generated-playwright"
    p = fw / "reports" / "results.json"
    if not p.exists():
        return
    data = json.loads(p.read_text(encoding="utf-8"))
    argv = data.get("config", {}).get("argv") or []
    parsed = parse_playwright_json(data)
    ev = resolve_execution_evidence({}, fw, "demoqasite")
    if "--list" in argv:
        # Discovery-only output must never become the execution truth.
        assert ev["execution_status"] == "PASS"
        assert ev["passed_count"] == 5
        assert ev["skipped_count"] == 0
    else:
        # A normal report may represent PASS, FAIL, or SKIPPED depending on the
        # machine/network state that produced the attached artifact. The parser must
        # faithfully count what is present instead of assuming a historical result.
        total = parsed["passed_count"] + parsed["failed_count"] + parsed["skipped_count"]
        assert total >= 1
        assert ev["evidence_confidence"] in {"HIGH", "MEDIUM"}


def test_authoritative_normalized_testcase_contains_all_five_scenarios():
    root = Path(__file__).resolve().parents[1]
    p = root / "testcases" / "module2_uploaded" / "demoqasite" / "demoqasite.scenarios.json"
    if not p.exists():
        return
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["scenario_count"] == 5
    ids = [s["id"] for s in data["scenarios"]]
    assert ids == [f"TC_HOMEPAGE_00{i}" for i in range(1, 6)]


def test_codex_reference_contains_all_five_real_scenarios_without_plan_truncation():
    from astra_eval import runner
    root = Path(__file__).resolve().parents[1]
    handoff = root / "artifacts" / "handoffs" / "demoqasite-generation-handoff.json"
    if not handoff.exists():
        return
    result = runner._walk_result(runner._load_json(handoff))
    normalized, scenarios = runner.discover_normalized_scenarios(root, "demoqasite")
    text = runner._reference_text(result=result, source="", normalized_path=normalized, scenarios=scenarios)
    assert len(text) < 10000
    for i in range(1, 6):
        assert f"TC_HOMEPAGE_00{i}" in text


def test_real_generated_dependencies_include_framework_helpers_for_judge_context():
    from astra_eval.evidence import resolve_relative_imports
    root = Path(__file__).resolve().parents[1]
    fw = root / "generated-playwright"
    seeds = [fw / "tests/generated/demoqasite.spec.ts", fw / "pages/DemoqasitePage.ts", fw / "pageObjects/DemoqasitePage.objects.ts"]
    if not all(p.exists() for p in seeds):
        return
    deps = resolve_relative_imports(seeds, fw)
    names = {p.name for p in deps}
    assert {"BasePage.ts", "SmartLocator.ts", "locatorFactory.ts"}.issubset(names)
