from __future__ import annotations

from pathlib import Path

from astra_cli.framework_architecture import analyze_framework, build_generation_plan, validate_changed_paths
from astra_cli.bdd_codegen import generate as generate_bdd


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def make_racpad(tmp_path: Path) -> Path:
    root = tmp_path / 'racpad'
    _write(root / 'package.json', '{"devDependencies":{"@playwright/test":"^1.60.0"}}')
    _write(root / 'tsconfig.json', '''{
      // comments are valid in tsconfig and alias values contain /* wildcards
      "compilerOptions": {"baseUrl":".","paths":{
        "@pages/*":["src/main/pages/*"],
        "@base/*":["src/main/ui_base/*"],
        "@config/*":["src/main/config/*"],
        "@fixtures/*":["src/test/resources/fixtures/*"],
        "@testData/*":["src/test/resources/testData/*"]
      }}
    }''')
    _write(root / 'playwright.config.ts', "export default { testDir: './src/test/specs', projects: [] };\n")
    _write(root / 'src/main/config/environment.ts', "export const resolveBaseUrl=()=>process.env.BASE_URL;\n")
    _write(root / 'src/main/ui_base/base.page.ts', "export class BasePage { constructor(protected page:any){} }\n")
    _write(root / 'src/main/pages/shared/microsoft-login.page.ts', '''
      import { BasePage } from '@base/base.page';
      export class MicrosoftLoginPage extends BasePage {
        async goto(url: string): Promise<void> { await this.page.goto(url); }
        async login(credentials: {username:string,password:string}): Promise<void> { void credentials; }
      }
    ''')
    _write(root / 'src/main/pages/inventory/home.page.ts', '''
      import { BasePage } from '@base/base.page';
      export class HomePage extends BasePage {
        private readonly inventoryTab = this.page.getByRole('button', {name:'Inventory'});
        async clickInventoryTab(): Promise<InventoryMenuPage> { await this.inventoryTab.click(); return new InventoryMenuPage(this.page); }
      }
      export class InventoryMenuPage extends BasePage {
        async clickSearchInventory(): Promise<ItemSearchPage> { return new ItemSearchPage(this.page); }
      }
      export class ItemSearchPage extends BasePage {
        async search(data: Record<string,unknown>): Promise<this> { void data; return this; }
        async hasSearchResults(): Promise<boolean> { return true; }
      }
    ''')
    _write(root / 'src/test/resources/fixtures/inventory/test-fixture.ts', "export const testDetails:any={each:()=>{}}; export const test:any={}; export const expect:any={};\n")
    _write(root / 'src/test/resources/testData/inventory/inventory.yaml', "INV-1:\n  DEFAULT:\n    ENGLISH:\n      - itemNo: '9999'\n")
    _write(root / 'src/test/specs/inventory/inventory-search.spec.ts', '''
      import { testDetails } from '@fixtures/inventory/test-fixture';
      import { MicrosoftLoginPage as LoginPage } from '@pages/shared/microsoft-login.page';
      import { HomePage } from '@pages/inventory/home.page';
      testDetails.each([{title:'Search inventory',testCaseId:'INV-1',featureName:'inventory'}], async ({page,testData}:any) => {
        const loginPage = new LoginPage(page);
        await loginPage.goto('x');
        await loginPage.login(testData as any);
        const homePage = new HomePage(page);
        const menu = await homePage.clickInventoryTab();
        const searchPage = await menu.clickSearchInventory();
        await searchPage.search(testData);
        await searchPage.hasSearchResults();
      });
    ''')
    return root


def test_detects_racpad_with_tsconfig_wildcards(tmp_path: Path):
    root = make_racpad(tmp_path)
    profile = analyze_framework(root, module_hint='inventory', feature='inventory')
    assert profile['ok']
    assert profile['racpad_signature'] is True
    assert profile['family'] == 'racpad_enterprise_playwright'
    assert profile['module'] == 'inventory'
    assert profile['expected_spec_root'] == 'src/test/specs/inventory'
    assert profile['spec_style']['dominant_fixture_import'] == '@fixtures/inventory/test-fixture'
    assert '@pages/*' in profile['tsconfig_aliases']


def test_plan_surfaces_analog_spec_and_composite_login(tmp_path: Path):
    root = make_racpad(tmp_path)
    scenarios = [{
        'id': 'NEW-1', 'title': 'Search inventory', 'steps': [
            {'action': 'goto', 'target': 'application'},
            {'action': 'fill', 'target': 'username'},
            {'action': 'fill', 'target': 'password'},
            {'action': 'click', 'target': 'inventory tab'},
            {'action': 'click', 'target': 'search inventory'},
            {'action': 'verify', 'target': 'search results'},
        ]
    }]
    plan = build_generation_plan(root, 'inventory', scenarios, module_hint='inventory')
    assert plan['ok']
    scenario = plan['scenario_plans'][0]
    assert scenario['best_analog_spec']['file'].endswith('inventory-search.spec.ts')
    assert any(item['decision'] == 'reuse_composite_login_method' for item in scenario['composite_reuse'])
    assert any((step.get('reuse_method') or {}).get('name') == 'clickInventoryTab' for step in scenario['steps'])


def test_architecture_guard_rejects_wrong_module_and_js_twin(tmp_path: Path):
    root = make_racpad(tmp_path)
    _write(root / 'src/main/pages/inventory/home.page.js', '// stale emitted JS\n')
    guard = validate_changed_paths(root, [
        'src/test/specs/accountmanagement/bad.spec.ts',
        'src/main/pages/inventory/home.page.js',
    ], 'inventory', 'racpad_enterprise_playwright')
    assert guard['ok'] is False
    rules = {x['rule'] for x in guard['violations']}
    assert 'racpad_spec_outside_module_project' in rules
    assert 'never_modify_js_when_ts_twin_exists' in rules


def test_cucumber_is_proposal_only_when_racpad_runtime_missing(tmp_path: Path):
    root = make_racpad(tmp_path)
    plan = build_generation_plan(root, 'inventory', [{'id':'NEW-1','title':'Example','steps':[]}], module_hint='inventory')
    payload = {'scenarios': [{'id':'NEW-1','title':'Example','steps':[]}]}
    result = generate_bdd(str(root), 'inventory', payload, 'both', False, architecture_plan=plan)
    assert result['ok'] is True
    assert result['proposal_only'] is True
    assert Path(result['proposal_file']).exists()
    assert not (root / 'cucumber.mjs').exists()


def test_architecture_codex_restores_only_unapproved_foundation_and_keeps_testcase_files(tmp_path: Path, monkeypatch):
    from astra_cli import architecture_codegen

    root = make_racpad(tmp_path)
    original_config = (root / 'playwright.config.ts').read_text(encoding='utf-8')
    plan = build_generation_plan(root, 'inventory', [{'id':'NEW-1','title':'Search inventory','steps':[]}], module_hint='inventory')

    def fake_codex(prompt: str, *, cwd: str | Path, sandbox: str):
        cwd = Path(cwd)
        (cwd / 'playwright.config.ts').write_text('// unauthorized change\n', encoding='utf-8')
        spec = cwd / 'src/test/specs/inventory/new-generated.spec.ts'
        spec.write_text("import { test } from '@fixtures/inventory/test-fixture';\nimport { HomePage } from '@pages/inventory/home.page';\ntest('x', async ({page}:any)=>{ const screen=new HomePage(page); await screen.clickInventoryTab(); });\n", encoding='utf-8')
        return {'ok': True, 'returncode': 0, 'stdout': '{}', 'stderr': ''}

    monkeypatch.setattr(architecture_codegen, 'codex_exec', fake_codex)
    result = architecture_codegen.generate_with_codex(str(root), plan, {'scenarios': []}, allow_foundation_changes=False, validate=False)
    assert result['ok'] is False
    assert result['rollback'] is not None
    assert (root / 'playwright.config.ts').read_text(encoding='utf-8') == original_config
    retained_specs = list((root / 'src/test/specs/inventory').glob('*.spec.ts'))
    assert retained_specs, 'testcase-scoped generated spec should remain after failure'
    assert not (root / 'src/test/specs/inventory/new-generated.spec.ts').exists()
    assert any(v.get('rule') == 'unauthorized_framework_foundation_changes_auto_restored' for v in result['architecture_validation'].get('warnings', []))
