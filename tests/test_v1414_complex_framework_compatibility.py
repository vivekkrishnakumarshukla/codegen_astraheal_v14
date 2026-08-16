from __future__ import annotations

import json
from pathlib import Path

from astra_cli.architecture_codegen import _foundation_change, _semantic_reality_guard
from astra_cli.framework_architecture import (
    analyze_framework,
    architecture_prompt,
    build_generation_plan,
    validate_changed_paths,
)


def _write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _package(root: Path, deps: dict[str, str]) -> None:
    _write(root / "package.json", json.dumps({"devDependencies": deps}, indent=2))


def _make_racpad(root: Path) -> Path:
    _package(root, {"@playwright/test": "^1.59.1", "typescript": "^5.4.5"})
    _write(root / "tsconfig.json", json.dumps({"compilerOptions": {"paths": {
        "@pages/*": ["src/main/pages/*"], "@fixtures/*": ["src/test/resources/fixtures/*"],
        "@testData/*": ["src/test/resources/testData/*"], "@config/*": ["src/main/config/*"],
        "@dataLoader/*": ["src/test/resources/data-loader/*"],
    }}}))
    _write(root / "playwright.config.ts", "export default { testDir: './src/test/specs' };\n")
    _write(root / "src/main/config/environment.ts", "export const env={};\n")
    _write(root / "src/main/ui_base/base.page.ts", "export class BasePage {}\n")
    _write(root / "src/main/pages/inventory/HomePage.ts", "export class HomePage { async search(){} }\n")
    _write(root / "src/test/resources/fixtures/inventory/test-fixture.ts", "export const testDetails:any={};\n")
    _write(root / "src/test/resources/testData/inventory/input.yaml", "x: 1\n")
    _write(root / "src/test/resources/data-loader/inventory/yaml-data-loader.ts", "export const load=()=>({});\n")
    _write(root / "src/test/specs/inventory/search.spec.ts", "import { testDetails } from '@fixtures/inventory/test-fixture';\ntestDetails('search',async()=>{});\n")
    return root


def _make_hybrid_cucumber(root: Path) -> Path:
    _package(root, {
        "@playwright/test": "^1.59.1", "@cucumber/cucumber": "^12.8.2",
        "ts-node": "^10.9.2", "typescript": "^5.4.5",
    })
    _write(root / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@pages/*": ["src/pages/*"]}}}))
    _write(root / "playwright.config.ts", "export default { testDir: './src/tests' };\n")
    _write(root / ".cucumberrc.json", json.dumps({"default": {
        "paths": ["src/features/**/*.feature"],
        "require": ["src/world/CustomWorld.ts", "src/hooks/CucumberHooks.ts", "src/steps/**/*.ts"],
        "requireModule": ["ts-node/register"], "format": ["progress"],
    }}, indent=2))
    _write(root / "src/tests/seed.spec.ts", "import { test } from '@playwright/test'; test('seed',async()=>{});\n")
    _write(root / "src/base/BasePage.ts", "import { Page } from '@playwright/test'; export class BasePage { constructor(protected page:Page){} }\n")
    _write(root / "src/base/PageLocator.ts", "import { Locator } from '@playwright/test'; export type PageLocator={locator:Locator};\n")
    _write(root / "src/pages/LoginPage.ts", "import { Page } from '@playwright/test'; import { BasePage } from '../base/BasePage'; export class LoginPage extends BasePage { async login(){ await this.page.getByRole('button',{name:'Login'}).click(); } }\n")
    _write(root / "src/features/login.feature", "Feature: Login\n  Scenario: User can login\n    When user login to application\n    Then dashboard is visible\n")
    _write(root / "src/world/CustomWorld.ts", "import { setWorldConstructor, World } from '@cucumber/cucumber'; export class CustomWorld extends World {} setWorldConstructor(CustomWorld);\n")
    _write(root / "src/hooks/CucumberHooks.ts", "import { Before, After } from '@cucumber/cucumber'; Before(async function(){}); After(async function(){});\n")
    _write(root / "src/steps/LoginSteps.ts", "import { When, Then } from '@cucumber/cucumber'; When('user login to application',async function(){}); Then('dashboard is visible',async function(){});\n")
    _write(root / "src/testData/login.json", '{"user":"env"}\n')
    return root


def test_racpad_complex_module_contract_is_preserved(tmp_path: Path):
    root = _make_racpad(tmp_path / "racpad")
    profile = analyze_framework(root, module_hint="inventory", feature="inventory")
    contract = profile["framework_contract"]
    assert profile["family"] == "racpad_enterprise_playwright"
    assert profile["runner_mode"] == "playwright_test"
    assert contract["spec_root"] == "src/test/specs/inventory"
    assert contract["page_roots"] == ["src/main/pages"]
    assert contract["fixture_roots"] == ["src/test/resources/fixtures"]
    assert profile["spec_style"]["dominant_fixture_import"] == "@fixtures/inventory/test-fixture"


def test_hybrid_cucumber_src_layout_and_world_hooks_are_detected(tmp_path: Path):
    root = _make_hybrid_cucumber(tmp_path / "hybrid")
    profile = analyze_framework(root, feature="login")
    c = profile["framework_contract"]
    assert profile["runner_mode"] == "hybrid"
    assert profile["family"] == "hybrid_enterprise_pom_playwright"
    assert c["page_roots"] == ["src/pages"]
    assert c["locator_roots"] == []
    assert c["locator_ownership"] == "page_class"
    assert c["feature_roots"] == ["src/features"]
    assert c["step_definition_roots"] == ["src/steps"]
    assert c["cucumber_world_roots"] == ["src/world"]
    assert c["cucumber_hook_roots"] == ["src/hooks"]
    assert c["cucumber_config"]["require_module"] == ["ts-node/register"]
    assert len(profile["cucumber_step_index"]) == 2
    assert len(profile["feature_reuse_index"]) == 1


def test_hybrid_generation_plan_preserves_native_cucumber_naming_and_roots(tmp_path: Path):
    root = _make_hybrid_cucumber(tmp_path / "hybrid")
    scenarios = [{"id": "TC_LOGIN_001", "title": "User can login", "steps": [
        {"action": "login", "target": "application"}, {"action": "verify", "target": "dashboard is visible"},
    ]}]
    plan = build_generation_plan(root, "customer-login", scenarios, spec_name="customer-login")
    cg = plan["cucumber_generation_contract"]
    assert cg["expected_feature_path"] == "src/features/customer-login.feature"
    assert cg["recommended_step_root"] == "src/steps"
    assert cg["new_step_filename_hint"] == "CustomerLoginSteps.ts"
    assert cg["preserve_existing_world_hooks"] is True
    prompt = architecture_prompt(plan, {"feature": "customer-login", "scenarios": scenarios})
    assert "CUCUMBER LAYOUT FIDELITY" in prompt
    assert "WORLD/HOOK FIDELITY" in prompt
    assert "ts-node/register" in prompt


def test_cucumber_wrong_layout_and_world_hook_redefinition_are_blocked(tmp_path: Path):
    root = _make_hybrid_cucumber(tmp_path / "hybrid")
    profile = analyze_framework(root, feature="login")
    _write(root / "features/generated.feature", "Feature: x\n  Scenario: x\n    Given x\n")
    _write(root / "features/step-definitions/x.steps.ts", "import { Before, Given } from '@cucumber/cucumber'; Before(()=>{}); Given('x',()=>{});\n")
    result = validate_changed_paths(root, ["features/generated.feature", "features/step-definitions/x.steps.ts"], "", profile["family"], profile["framework_contract"])
    rules = {v["rule"] for v in result["violations"]}
    assert "feature_outside_discovered_cucumber_root" in rules
    assert "step_definition_outside_discovered_cucumber_root" in rules
    assert "cucumber_step_must_preserve_existing_world_hooks" in rules


def test_duplicate_cucumber_expression_is_deterministically_blocked(tmp_path: Path):
    root = _make_hybrid_cucumber(tmp_path / "hybrid")
    profile = analyze_framework(root, feature="login")
    _write(root / "src/steps/NewLoginSteps.ts", "import { When } from '@cucumber/cucumber'; When('user login to application', async function(){});\n")
    result = validate_changed_paths(root, ["src/steps/NewLoginSteps.ts"], "", profile["family"], profile["framework_contract"])
    assert any(v["rule"] == "duplicate_cucumber_step_expression" for v in result["violations"])


def test_cucumber_scenario_fidelity_blocks_extra_hallucinated_scenario(tmp_path: Path):
    root = _make_hybrid_cucumber(tmp_path / "hybrid")
    feature = root / "src/features/generated.feature"
    _write(feature, "Feature: Login\n  Scenario: User can login\n    When user login to application\n    Then dashboard is visible\n  Scenario: Invented admin deletion\n    When I delete every admin\n")
    normalized = {"scenarios": [{"id": "TC_LOGIN_001", "title": "User can login", "steps": [
        {"action": "login", "target": "application"}, {"action": "verify", "target": "dashboard is visible"},
    ]}]}
    plan = build_generation_plan(root, "login", normalized["scenarios"])
    guard = _semantic_reality_guard(root, ["src/features/generated.feature"], normalized, plan)
    rules = {v["rule"] for v in guard["violations"]}
    assert "cucumber_scenario_count_mismatch" in rules
    assert "cucumber_extra_ungrounded_scenarios" in rules


def test_existing_cucumber_world_and_hooks_are_foundation_changes():
    assert _foundation_change("src/world/CustomWorld.ts") is True
    assert _foundation_change("src/hooks/CucumberHooks.ts") is True
    assert _foundation_change(".cucumberrc.json") is True
