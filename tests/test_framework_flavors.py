from __future__ import annotations

import json
from pathlib import Path

from astra_cli.framework_architecture import analyze_framework, build_generation_plan, validate_changed_paths
from astra_cli.runtime_preflight import check_framework_runtime
from astra_cli.bdd_codegen import generate as generate_bdd


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def _package(root: Path, deps: dict[str, str]) -> None:
    _write(root / 'package.json', json.dumps({'devDependencies': deps}))


def test_simple_playwright_stays_simple_and_does_not_invent_pom(tmp_path: Path):
    root = tmp_path / 'simple'
    _package(root, {'@playwright/test': '^1.62.0', 'typescript': '^5.9.0'})
    _write(root / 'playwright.config.ts', "export default { testDir: './tests' };\n")
    _write(root / 'tests/example.spec.ts', "import { test, expect } from '@playwright/test'; test('home', async ({page})=>{ await page.goto('/'); await expect(page).toHaveTitle(/x/); });\n")
    profile = analyze_framework(root, feature='home')
    assert profile['family'] == 'simple_playwright'
    assert profile['flavor'] == 'simple'
    assert profile['runner_mode'] == 'playwright_test'
    assert profile['expected_spec_root'] == 'tests'
    assert profile['framework_contract']['locator_ownership'] == 'spec'
    assert 'simple' in profile['rule_profiles_applied']


def test_pom_framework_reuses_page_methods_and_forbids_raw_locator_in_spec(tmp_path: Path):
    root = tmp_path / 'pom'
    _package(root, {'@playwright/test': '^1.62.0', 'typescript': '^5.9.0'})
    _write(root / 'playwright.config.ts', "export default { testDir: './tests' };\n")
    _write(root / 'pages/LoginPage.ts', """
      import { Page } from '@playwright/test';
      export class LoginPage {
        private readonly user = this.page.getByLabel('User');
        constructor(private page: Page) {}
        async fillUser(username: string): Promise<void> { await this.user.fill(username); }
      }
    """)
    _write(root / 'tests/login.spec.ts', "import { test } from '@playwright/test'; import { LoginPage } from '../pages/LoginPage'; test('login', async ({page})=>{ const p=new LoginPage(page); await p.fillUser('x'); });\n")
    profile = analyze_framework(root, feature='login')
    assert profile['family'] == 'pom_playwright'
    assert profile['framework_contract']['locator_ownership'] == 'page_class'
    plan = build_generation_plan(root, 'login', [{'id':'L1','title':'login','steps':[{'action':'fill','target':'user'}]}])
    assert plan['scenario_plans'][0]['steps'][0]['reuse_method']['name'] == 'fillUser'
    bad = root / 'tests/new.spec.ts'
    _write(bad, "import { test } from '@playwright/test'; test('x', async ({page})=>{ await page.getByRole('button').click(); });\n")
    guard = validate_changed_paths(root, ['tests/new.spec.ts'], '', profile['family'], profile['framework_contract'])
    assert guard['ok'] is False
    assert any(v['rule'] == 'raw_locator_in_spec_forbidden_when_page_layer_exists' for v in guard['violations'])


def test_layered_pom_detects_separate_locator_repository(tmp_path: Path):
    root = tmp_path / 'layered'
    _package(root, {'@playwright/test': '^1.62.0', 'typescript': '^5.9.0'})
    _write(root / 'playwright.config.ts', "export default { testDir: './tests' };\n")
    _write(root / 'pageObjects/HomePage.objects.ts', "export const HomePageObjects={ elements:{strategy:'role',value:'Elements'} };\n")
    _write(root / 'pages/HomePage.ts', """
      import { Page } from '@playwright/test';
      import { HomePageObjects } from '../pageObjects/HomePage.objects';
      export class HomePage { constructor(private page:Page){} async clickElements():Promise<void>{ void HomePageObjects.elements; } }
    """)
    _write(root / 'tests/home.spec.ts', "import { test } from '@playwright/test'; import { HomePage } from '../pages/HomePage'; test('x', async ({page})=>{ await new HomePage(page).clickElements(); });\n")
    profile = analyze_framework(root, feature='home')
    assert profile['family'] == 'layered_pom_playwright'
    assert profile['framework_contract']['locator_ownership'] == 'locator_repository'
    assert 'pageObjects' in profile['framework_contract']['locator_roots']
    assert any(x['name'] == 'elements' for x in profile['reuse_index']['locators'])


def test_nested_enterprise_pom_applies_pom_and_enterprise_rules(tmp_path: Path):
    root = tmp_path / 'enterprise-pom'
    _package(root, {'@playwright/test': '^1.62.0', 'typescript': '^5.9.0'})
    _write(root / 'tsconfig.json', json.dumps({'compilerOptions': {'baseUrl': '.', 'paths': {'@pages/*':['src/pages/*'], '@fixtures/*':['src/test/fixtures/*']}}}))
    _write(root / 'playwright.config.ts', "export default { testDir: './src/test/specs' };\n")
    _write(root / 'src/pages/InventoryPage.ts', "import { Page } from '@playwright/test'; export class InventoryPage { constructor(private page:Page){} async search():Promise<void>{} }\n")
    _write(root / 'src/test/fixtures/test-fixture.ts', "export { test, expect } from '@playwright/test';\n")
    _write(root / 'src/test/specs/inventory/search.spec.ts', "import { test } from '@fixtures/test-fixture'; import { InventoryPage } from '@pages/InventoryPage'; test('search',async({page})=>{await new InventoryPage(page).search();});\n")
    profile = analyze_framework(root, module_hint='inventory', feature='inventory')
    assert profile['family'] == 'enterprise_pom_playwright'
    assert profile['flavor'] == 'pom'
    assert profile['framework_contract']['complexity'] == 'enterprise'
    assert profile['module'] == 'inventory'
    assert set(profile['rule_profiles_applied']) >= {'pom', 'enterprise'}


def test_native_cucumber_pom_is_combined_flavor(tmp_path: Path):
    root = tmp_path / 'cuke-pom'
    _package(root, {'@playwright/test':'^1.62.0','@cucumber/cucumber':'^12.0.0','typescript':'^5.9.0','tsx':'^4.20.0'})
    _write(root / 'cucumber.mjs', "export default { paths:['features/**/*.feature'], import:['features/steps/**/*.ts'] };\n")
    _write(root / 'pages/LoginPage.ts', "import { Page } from '@playwright/test'; export class LoginPage { constructor(private page:Page){} async login():Promise<void>{} }\n")
    _write(root / 'features/login.feature', 'Feature: Login\n  Scenario: Valid\n    Given I login\n')
    _write(root / 'features/steps/login.steps.ts', "import { Given } from '@cucumber/cucumber'; Given('I login', async function(){});\n")
    profile = analyze_framework(root, feature='login')
    assert profile['runner_mode'] == 'cucumber_js'
    assert profile['family'] == 'cucumber_pom_playwright'
    assert set(profile['rule_profiles_applied']) >= {'pom', 'cucumber'}
    assert profile['framework_contract']['feature_roots']
    assert profile['framework_contract']['step_definition_roots']
    assert any(step['expression'] == 'I login' for step in profile['cucumber_step_index'])


def test_missing_cucumber_runtime_creates_proposal_for_any_flavor(tmp_path: Path):
    root = tmp_path / 'simple'
    _package(root, {'@playwright/test':'^1.62.0','typescript':'^5.9.0'})
    _write(root / 'playwright.config.ts', "export default { testDir: './tests' };\n")
    _write(root / 'tests/a.spec.ts', "import { test } from '@playwright/test'; test('a',async()=>{});\n")
    plan = build_generation_plan(root, 'login', [{'id':'1','title':'Login','steps':[]}])
    plan['requested_output_mode'] = 'proposal_only'
    result = generate_bdd(str(root), 'login', {'scenarios':[{'id':'1','title':'Login','steps':[]}]}, 'cucumber', False, architecture_plan=plan)
    assert result['proposal_only'] is True
    assert Path(result['proposal_file']).exists()
    assert not (root / 'cucumber.mjs').exists()


def test_runtime_preflight_fails_before_generation_when_node_modules_missing(tmp_path: Path):
    root = tmp_path / 'runtime'
    _package(root, {'@playwright/test':'^1.62.0','typescript':'^5.9.0'})
    result = check_framework_runtime(root, runner_mode='playwright_test', auto_bootstrap=False)
    assert result['ok'] is False
    assert result['reason'] == 'dependencies_not_installed'
    assert '@playwright/test' in result['missing_dependencies']
    assert result['recommended_command'].startswith('npm')


def test_runtime_preflight_passes_when_declared_packages_installed(tmp_path: Path):
    root = tmp_path / 'runtime-ok'
    _package(root, {'@playwright/test':'^1.62.0','typescript':'^5.9.0'})
    _write(root / 'node_modules/@playwright/test/package.json', '{}')
    _write(root / 'node_modules/typescript/package.json', '{}')
    result = check_framework_runtime(root, runner_mode='playwright_test', auto_bootstrap=False)
    assert result['ok'] is True


def test_runner_validation_for_cucumber_does_not_require_playwright_spec(tmp_path: Path, monkeypatch):
    from astra_cli import architecture_codegen
    root = tmp_path / 'cuke'
    root.mkdir()
    called = {'cucumber': 0, 'playwright': 0}
    def fake_cucumber(_root, features):
        called['cucumber'] += 1
        assert features == ['features/login.feature']
        return {'ok': True}
    def fake_playwright(*args, **kwargs):
        called['playwright'] += 1
        return {'ok': True}
    monkeypatch.setattr(architecture_codegen, '_cucumber_dry_run', fake_cucumber)
    monkeypatch.setattr(architecture_codegen, '_playwright_list', fake_playwright)
    result = architecture_codegen._runner_validation(
        root,
        ['features/login.feature', 'features/steps/login.steps.ts'],
        {'runner_mode':'cucumber_js','requested_output_mode':'cucumber','framework_contract':{'runner_mode':'cucumber_js'}},
    )
    assert result['ok'] is True
    assert called == {'cucumber': 1, 'playwright': 0}


def test_runner_validation_for_hybrid_both_runs_both_gates(tmp_path: Path, monkeypatch):
    from astra_cli import architecture_codegen
    root = tmp_path / 'hybrid'
    root.mkdir()
    _write(root / 'tests/login.spec.ts', "import { test } from '@playwright/test'; test('x', async()=>{});\n")
    _write(root / 'features/login.feature', "Feature: Login\n  Scenario: Login\n    Given user is on login\n")
    called = {'cucumber': 0, 'playwright': 0}
    monkeypatch.setattr(architecture_codegen, '_cucumber_dry_run', lambda _root, features: called.__setitem__('cucumber', called['cucumber'] + 1) or {'ok': True})
    monkeypatch.setattr(architecture_codegen, '_playwright_list', lambda _root, specs, module: called.__setitem__('playwright', called['playwright'] + 1) or {'ok': True})
    result = architecture_codegen._runner_validation(
        root,
        ['tests/login.spec.ts', 'features/login.feature'],
        {'runner_mode':'hybrid','requested_output_mode':'both','framework_contract':{'runner_mode':'hybrid'}},
    )
    assert result['ok'] is True
    assert called == {'cucumber': 1, 'playwright': 1}
