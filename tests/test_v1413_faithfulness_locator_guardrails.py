from __future__ import annotations

from pathlib import Path

from astra_cli.architecture_codegen import _semantic_reality_guard
from astra_cli.framework_architecture import architecture_prompt
from astra_eval.metrics import aut_reality_metrics, scenario_coverage_metrics, scan_code_quality
from astra_eval.runner import evaluate


def _normalized() -> dict:
    return {
        "feature": "demoqasite",
        "scenarios": [
            {"id": "TC_HOMEPAGE_001", "title": "Open homepage", "steps": [{"action": "open", "target": "DemoQA homepage"}]},
            {"id": "TC_HOMEPAGE_002", "title": "Verify title", "steps": [{"action": "verify", "target": "page title"}]},
        ],
    }


def test_reality_guard_blocks_whole_aut_html_mock(tmp_path: Path):
    spec = tmp_path / "tests" / "generated" / "demoqasite.spec.ts"
    spec.parent.mkdir(parents=True)
    spec.write_text(
        """import { test } from '@playwright/test';
"
        "test.beforeEach(async ({ page }) => {\n"
        "  await page.route('**/*', route => route.fulfill({ contentType: 'text/html', body: '<!doctype html><html><body>fake</body></html>' }));\n"
        "});\n"
        "test('TC_HOMEPAGE_001 Open homepage', async () => {});\n"
        "test('TC_HOMEPAGE_002 Verify title', async () => {});\n"
        """,
        encoding="utf-8",
    )
    guard = _semantic_reality_guard(
        tmp_path, ["tests/generated/demoqasite.spec.ts"], _normalized(),
        {"runtime": {"base_url": "https://demoqa.com/"}},
    )
    assert guard["ok"] is False
    assert any(v["rule"] == "synthetic_aut_replacement_forbidden" for v in guard["violations"])
    reality = aut_reality_metrics([spec], _normalized()["scenarios"])
    assert reality["score"] == 0.0
    assert reality["unsupported_synthetic_aut_replacement"] is True


def test_reality_guard_allows_explicit_mocking_intent(tmp_path: Path):
    spec = tmp_path / "mock.spec.ts"
    spec.write_text(
        "await page.route('**/*', route => route.fulfill({contentType:'text/html', body:'<html>stub</html>'}));",
        encoding="utf-8",
    )
    normalized = {"scenarios": [{"id": "TC_MOCK_001", "title": "Mock server response", "steps": [{"target": "stub the page response"}]}]}
    guard = _semantic_reality_guard(tmp_path, ["mock.spec.ts"], normalized, {"runtime": {"base_url": "https://example.test"}})
    assert not any(v["rule"] == "synthetic_aut_replacement_forbidden" for v in guard["violations"])


def test_scenario_coverage_ignores_test_base_url_false_positive(tmp_path: Path):
    spec = tmp_path / "feature.spec.ts"
    spec.write_text(
        """const TEST_BASE_URL = 'https://example.test';
"
        "test('TC_HOMEPAGE_001 one', async () => {});\n"
        "test('TC_HOMEPAGE_002 two', async () => {});\n"
        """,
        encoding="utf-8",
    )
    out = scenario_coverage_metrics(_normalized()["scenarios"], [spec])
    assert out["tp"] == 2 and out["fp"] == 0 and out["fn"] == 0
    assert out["f1"] == 1.0


def test_locator_strategy_score_distinguishes_role_from_text(tmp_path: Path):
    text_repo = tmp_path / "TextPage.objects.ts"
    role_repo = tmp_path / "RolePage.objects.ts"
    text_repo.write_text("export const x={card:{strategy:'text', value:'Elements'}};", encoding="utf-8")
    role_repo.write_text("export const x={card:{strategy:'role', value:'Elements', role:'link'}};", encoding="utf-8")
    text_score = scan_code_quality([text_repo])["locator_stability_score"]
    role_score = scan_code_quality([role_repo])["locator_stability_score"]
    assert text_score == 0.8
    assert role_score == 0.98
    assert role_score > text_score


def test_real_attached_demoqa_evaluation_has_locator_score_and_zero_scenario_fp():
    root = Path(__file__).resolve().parents[1]
    fw = root / "generated-playwright"
    handoff = root / "artifacts" / "handoffs" / "demoqasite-generation-handoff.json"
    if not handoff.exists():
        return
    report = evaluate(
        framework=str(fw), feature="demoqasite", handoff=str(handoff), judge="none",
        out_dir=str(root / "artifacts" / "evaluation-test-v1413" / "demoqasite"),
    )
    cq = report["metrics"]["code_quality"]
    sc = report["metrics"]["scenario_coverage"]
    assert cq["locator_stability_score"] is not None
    assert cq["locator_definitions"] >= 6
    assert cq["locator_file_count"] >= 1
    assert sc["tp"] == 5 and sc["fp"] == 0 and sc["fn"] == 0 and sc["f1"] == 1.0
    # Machine-attached artifacts can reflect either the historical synthetic-AUT
    # repair or a later regenerated real-AUT spec. The evaluator must make the hard
    # blocker agree with the actual source evidence rather than a version assumption.
    synthetic = report["metrics"]["aut_reality"]["unsupported_synthetic_aut_replacement"]
    blockers = report["aggregate"]["hard_blockers"]
    assert ("unsupported_synthetic_aut_replacement" in blockers) is bool(synthetic)
    if synthetic:
        assert report["aggregate"]["passed"] is False


def test_codex_prompt_contains_real_aut_and_locator_provenance_guards():
    plan = {
        "framework_path": "C:/fw", "framework_family": "generic_playwright", "framework_flavor": "layered_pom",
        "runner_mode": "playwright_test", "framework_contract": {"architecture": "layered_pom", "runner_mode": "playwright_test"},
        "fixture_import": "@playwright/test", "generation_naming": {}, "scenario_plans": [], "runtime": {"base_url": "https://demoqa.com"},
    }
    prompt = architecture_prompt(plan, _normalized())
    assert "REAL-AUT FIDELITY GUARD" in prompt
    assert "LOCATOR PROVENANCE GUARD" in prompt
    assert "SCENARIO FIDELITY GUARD" in prompt
    assert "route.fulfill" in prompt


def test_reality_guard_blocks_downgrade_of_browser_proven_role_locator(tmp_path: Path):
    repo = tmp_path / "pageObjects" / "DemoqasitePage.objects.ts"
    repo.parent.mkdir(parents=True)
    repo.write_text(
        "export const x={elementsCard:{strategy:'text', value:'Elements'}};",
        encoding="utf-8",
    )
    plan = {
        "runtime": {"base_url": "https://demoqa.com/"},
        "browser_grounding_evidence": {
            "scenarios": [{
                "scenario_id": "TC_HOMEPAGE_001",
                "steps": [{
                    "step_index": 1,
                    "ok": True,
                    "locator": {
                        "strategy": "role",
                        "role": "link",
                        "value": "Elements",
                        "playwright_expression": 'page.getByRole("link", { name: "Elements", exact: true })',
                        "stability_score": 103,
                        "approval": {"approved": True},
                    },
                }],
            }],
        },
    }
    guard = _semantic_reality_guard(
        tmp_path,
        ["pageObjects/DemoqasitePage.objects.ts"],
        {"scenarios": [{"id": "TC_HOMEPAGE_001", "title": "Elements"}]},
        plan,
    )
    assert guard["ok"] is False
    violation = next(v for v in guard["violations"] if v["rule"] == "grounded_locator_strategy_downgrade")
    assert violation["browser_proven_strategy"] == "role"
    assert violation["persisted_strategy"] == "text"
    assert violation["stability_score"] == 103


def test_reality_guard_accepts_browser_proven_role_locator(tmp_path: Path):
    repo = tmp_path / "pageObjects" / "DemoqasitePage.objects.ts"
    repo.parent.mkdir(parents=True)
    repo.write_text(
        "export const x={elementsCard:{strategy:'role', value:'Elements', role:'link'}};",
        encoding="utf-8",
    )
    plan = {
        "runtime": {"base_url": "https://demoqa.com/"},
        "failure_locator_recovery_evidence": {
            "grounding": {
                "scenarios": [{
                    "scenario_id": "TC_HOMEPAGE_001",
                    "steps": [{
                        "step_index": 1,
                        "locator": {
                            "strategy": "role", "role": "link", "value": "Elements",
                            "approved": True, "stability_score": 103,
                        },
                    }],
                }],
            },
        },
    }
    guard = _semantic_reality_guard(
        tmp_path,
        ["pageObjects/DemoqasitePage.objects.ts"],
        {"scenarios": [{"id": "TC_HOMEPAGE_001", "title": "Elements"}]},
        plan,
    )
    assert guard["ok"] is True
    assert guard["locator_provenance_checked"] is True
    assert guard["locator_provenance_violations"] == []


def test_repair_cannot_convert_live_failure_into_synthetic_html_pass(tmp_path: Path, monkeypatch):
    from astra_cli import architecture_codegen as ac

    root = tmp_path / "repo"
    (root / "tests" / "generated").mkdir(parents=True)
    (root / "package.json").write_text('{"devDependencies":{"@playwright/test":"1.62.0"}}', encoding="utf-8")
    plan = {
        "feature": "demoqasite",
        "framework_family": "simple_playwright",
        "framework_flavor": "simple",
        "runner_mode": "playwright_test",
        "requested_output_mode": "playwright",
        "module": "",
        "fixture_import": "@playwright/test",
        "framework_contract": {"architecture": "simple", "runner_mode": "playwright_test", "page_roots": [], "locator_roots": []},
        "generation_naming": {"spec_stem": "demoqasite", "expected_spec_path": "tests/generated/demoqasite.spec.ts"},
        "runtime": {"base_url": "https://demoqa.com/"},
        "browser_grounding_policy": {"enabled": True, "mode": "codex_mcp_on_demand"},
    }
    normalized = {"scenarios": [
        {"id": "TC_HOMEPAGE_001", "title": "Open homepage", "steps": [{"action": "open", "target": "DemoQA homepage"}]},
        {"id": "TC_HOMEPAGE_002", "title": "Verify title", "steps": [{"action": "verify", "target": "page title"}]},
    ]}
    calls = {"codex": 0, "execute": 0}

    def fake_codex(prompt, *, cwd, codex_env=None, model=""):
        calls["codex"] += 1
        spec = cwd / "tests" / "generated" / "demoqasite.spec.ts"
        if calls["codex"] == 1:
            spec.write_text(
                "import { test } from '@playwright/test';\n"
                "test('TC_HOMEPAGE_001 Open homepage', async ({page}) => { await page.goto('https://demoqa.com/'); });\n"
                "test('TC_HOMEPAGE_002 Verify title', async ({page}) => { await page.goto('https://demoqa.com/'); });\n",
                encoding="utf-8",
            )
        else:
            spec.write_text(
                "import { test } from '@playwright/test';\n"
                "test.beforeEach(async ({page}) => { await page.route('**/*', route => route.fulfill({contentType:'text/html', body:'<!doctype html><html><body>DemoQA</body></html>'})); });\n"
                "test('TC_HOMEPAGE_001 Open homepage', async ({page}) => {});\n"
                "test('TC_HOMEPAGE_002 Verify title', async ({page}) => {});\n",
                encoding="utf-8",
            )
        return {"ok": True, "stdout": "{}", "stderr": ""}

    def fake_execute(*args, **kwargs):
        calls["execute"] += 1
        return {
            "ok": False,
            "execution_status": "FAIL",
            "checks": {"playwright_run": {"ok": False, "stderr": "Expected title DemoQA but received blank page"}},
        }

    monkeypatch.setattr(ac, "_codex_generate_call", fake_codex)
    monkeypatch.setattr(ac, "validate_changed_paths", lambda *a, **k: {"ok": True, "violations": [], "warnings": []})
    monkeypatch.setattr(ac, "_runner_execute", fake_execute)
    result = ac.generate_with_codex(str(root), plan, normalized, validate=True, require_execution=True, max_repair_attempts=1)

    assert result["ok"] is False
    assert calls["codex"] == 2
    # The synthetic repair is rejected before a second browser execution can masquerade as PASS.
    assert calls["execute"] == 1
    assert any(v.get("rule") == "synthetic_aut_replacement_forbidden" for v in result["architecture_validation"]["violations"])
    assert result["rollback"]["performed"] is False
    assert result["rollback"]["pending"] is True
    assert (root / "tests" / "generated" / "demoqasite.spec.ts").exists()
