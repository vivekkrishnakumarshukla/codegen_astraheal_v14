from pathlib import Path


def test_user_spec_name_defaults_to_feature(tmp_path):
    from astra_cli.framework_architecture import build_generation_plan
    root = tmp_path / 'repo'
    (root / 'tests' / 'generated').mkdir(parents=True)
    (root / 'pages').mkdir()
    (root / 'pageObjects').mkdir()
    (root / 'package.json').write_text('{"devDependencies":{"@playwright/test":"1.62.0"}}', encoding='utf-8')
    (root / 'playwright.config.ts').write_text("export default { testDir: './tests' }", encoding='utf-8')
    plan = build_generation_plan(root, 'sampletest', [{'id':'TC_HOMEPAGE_001','title':'Home','steps':[]}])
    naming = plan['generation_naming']
    assert naming['spec_filename'] == 'sampletest.spec.ts'
    assert naming['expected_spec_path'].endswith('tests/generated/sampletest.spec.ts')
    assert naming['new_page_filename_hint'] == 'SampletestPage.ts'
    assert naming['new_locator_filename_hint'] == 'SampletestPage.objects.ts'
    assert naming['group_all_scenarios_in_one_spec'] is True


def test_explicit_spec_name_is_authoritative(tmp_path):
    from astra_cli.framework_architecture import build_generation_plan
    root = tmp_path / 'repo'
    (root / 'tests' / 'generated').mkdir(parents=True)
    (root / 'package.json').write_text('{"devDependencies":{"@playwright/test":"1.62.0"}}', encoding='utf-8')
    (root / 'playwright.config.ts').write_text("export default { testDir: './tests' }", encoding='utf-8')
    plan = build_generation_plan(root, 'homepage', [{'id':'1','title':'x','steps':[]}], spec_name='MySmoke.spec.ts')
    assert plan['generation_naming']['spec_filename'] == 'MySmoke.spec.ts'


def test_wrong_single_scenario_id_spec_is_renamed_before_execution(tmp_path, monkeypatch):
    from astra_cli import architecture_codegen as ac
    root = tmp_path / 'repo'
    (root / 'tests' / 'generated').mkdir(parents=True)
    (root / 'pages').mkdir()
    (root / 'pageObjects').mkdir()
    (root / 'package.json').write_text('{}', encoding='utf-8')
    plan = {
        'feature':'sampletest', 'framework_family':'layered_pom_playwright', 'runner_mode':'playwright_test',
        'requested_output_mode':'playwright', 'module':'', 'fixture_import':'@playwright/test',
        'framework_contract': {'architecture':'layered_pom','runner_mode':'playwright_test','expected_spec_root':'tests/generated',
                               'page_roots':['pages'],'locator_roots':['pageObjects'],'locator_ownership':'locator_repository'},
        'generation_naming': {'spec_stem':'sampletest','expected_spec_path':'tests/generated/sampletest.spec.ts',
                              'new_page_basename':'SampletestPage','new_locator_basename':'SampletestPage'},
    }
    def fake_codex(prompt, *, cwd, codex_env=None):
        (cwd / 'tests/generated/TC_HOMEPAGE_001.spec.ts').write_text("import { test } from '@playwright/test';\ntest('x', async()=>{});\n", encoding='utf-8')
        (cwd / 'pages/SampletestPage.ts').write_text('export class SampletestPage {}\n', encoding='utf-8')
        (cwd / 'pageObjects/SampletestPage.objects.ts').write_text('export const SampletestPageObjects = {};\n', encoding='utf-8')
        return {'ok':True,'stdout':'{}','stderr':''}
    monkeypatch.setattr(ac, '_codex_generate_call', fake_codex)
    monkeypatch.setattr(ac, 'validate_changed_paths', lambda *a, **k: {'ok':True,'violations':[],'warnings':[]})
    seen = {}
    def fake_run(root_path, changed, plan_arg, runtime_env=None):
        seen['changed'] = list(changed)
        assert (root_path / 'tests/generated/sampletest.spec.ts').exists()
        assert not (root_path / 'tests/generated/TC_HOMEPAGE_001.spec.ts').exists()
        return {'ok':True,'checks':{'playwright_run':{'ok':True}}}
    monkeypatch.setattr(ac, '_runner_execute', fake_run)
    result = ac.generate_with_codex(str(root), plan, {'scenarios':[{'id':'TC_HOMEPAGE_001'}]}, validate=True, require_execution=True, max_repair_attempts=1)
    assert result['ok'] is True
    assert 'tests/generated/sampletest.spec.ts' in result['changed_files']
    assert 'tests/generated/TC_HOMEPAGE_001.spec.ts' not in result['changed_files']
    assert result['architecture_validation']['spec_renamed_from'] == 'tests/generated/TC_HOMEPAGE_001.spec.ts'


def test_new_generic_support_file_must_derive_from_user_spec(tmp_path):
    from astra_cli.architecture_codegen import _validate_user_naming
    root = tmp_path / 'repo'; (root / 'tests/generated').mkdir(parents=True); (root / 'pages').mkdir(); (root / 'pageObjects').mkdir()
    (root / 'tests/generated/sampletest.spec.ts').write_text('', encoding='utf-8')
    (root / 'pages/HomePage.ts').write_text('', encoding='utf-8')
    plan = {'framework_family':'layered_pom_playwright','requested_output_mode':'playwright',
            'framework_contract':{'page_roots':['pages'],'locator_roots':['pageObjects']},
            'generation_naming':{'spec_stem':'sampletest','expected_spec_path':'tests/generated/sampletest.spec.ts'}}
    result = _validate_user_naming(root, {}, ['tests/generated/sampletest.spec.ts','pages/HomePage.ts'], plan)
    assert result['ok'] is False
    assert any(x['rule']=='new_page_file_must_derive_from_user_spec_name' for x in result['issues'])


def test_runtime_preflight_uses_configure_cache(tmp_path, monkeypatch):
    import astra_cli.runtime_preflight as rp
    root = tmp_path / 'repo'
    (root / 'node_modules/@playwright/test').mkdir(parents=True)
    (root / 'node_modules/playwright').mkdir(parents=True)
    (root / 'package.json').write_text('{"devDependencies":{"@playwright/test":"1.62.0","playwright":"1.62.0"}}', encoding='utf-8')
    (root / 'package-lock.json').write_text('{}', encoding='utf-8')
    (root / 'node_modules/@playwright/test/package.json').write_text('{"version":"1.62.0"}', encoding='utf-8')
    (root / 'node_modules/playwright/package.json').write_text('{"version":"1.62.0"}', encoding='utf-8')
    calls={'identity':0}
    monkeypatch.setattr(rp, 'check_playwright_runtime_identity', lambda *a, **k: calls.__setitem__('identity',calls['identity']+1) or {'ok':True})
    first = rp.check_framework_runtime(root, runner_mode='playwright_test', refresh_cache=True)
    second = rp.check_framework_runtime(root, runner_mode='playwright_test')
    assert first['ok'] is True and first['cached'] is False
    assert second['ok'] is True and second['cached'] is True
    assert calls['identity'] == 1


def test_cli_accepts_spec_name_without_breaking_feature_contract():
    from astra_cli.cli import build
    args = build().parse_args(['generate','--framework','repo','--source','tests.xlsx','--feature','homepage','--spec-name','sampletest'])
    assert args.feature == 'homepage'
    assert args.spec_name == 'sampletest'


def test_git_fast_change_detection_avoids_full_rescan(tmp_path, monkeypatch):
    from astra_cli import architecture_codegen as ac
    root = tmp_path / 'repo'; root.mkdir()
    f = root / 'tests' / 'generated' / 'sampletest.spec.ts'; f.parent.mkdir(parents=True); f.write_text('new', encoding='utf-8')
    before = {'tests/generated/sampletest.spec.ts': 'OLDHASH', 'unchanged.ts': 'SAME'}
    monkeypatch.setattr(ac, '_git_status_paths', lambda *_: {'tests/generated/sampletest.spec.ts'})
    monkeypatch.setattr(ac, '_tracked_files', lambda *_: (_ for _ in ()).throw(AssertionError('full rescan should not run')))
    after, changed = ac._after_state_fast(root, before, set())
    assert changed == ['tests/generated/sampletest.spec.ts']
    assert after['unchanged.ts'] == 'SAME'


def test_generation_allows_only_one_repair_rerun(tmp_path, monkeypatch):
    from astra_cli import architecture_codegen as ac
    root = tmp_path / 'repo'; (root / 'tests/generated').mkdir(parents=True)
    plan = {
        'feature':'sampletest','framework_family':'simple_playwright','runner_mode':'playwright_test',
        'requested_output_mode':'playwright','module':'','fixture_import':'@playwright/test',
        'framework_contract':{'architecture':'simple','runner_mode':'playwright_test','page_roots':[],'locator_roots':[]},
        'generation_naming':{'spec_stem':'sampletest','expected_spec_path':'tests/generated/sampletest.spec.ts'},
    }
    codex_calls={'count':0}
    def fake_codex(prompt, *, cwd, codex_env=None):
        codex_calls['count'] += 1
        (cwd/'tests/generated/sampletest.spec.ts').write_text("import { test } from '@playwright/test';\ntest('x', async()=>{});\n", encoding='utf-8')
        return {'ok':True,'stdout':'{}','stderr':''}
    monkeypatch.setattr(ac, '_codex_generate_call', fake_codex)
    monkeypatch.setattr(ac, 'validate_changed_paths', lambda *a, **k: {'ok':True,'violations':[],'warnings':[]})
    executions={'count':0}
    def fake_execute(*a, **k):
        executions['count'] += 1
        return {'ok': False, 'checks': {'playwright_run': {'ok': False}}}
    monkeypatch.setattr(ac, '_runner_execute', fake_execute)
    result=ac.generate_with_codex(str(root),plan,{'scenarios':[{'id':'1'}]},validate=True,require_execution=True,max_repair_attempts=1)
    assert result['ok'] is False
    assert executions['count'] == 2  # first run + one repair rerun only
    assert codex_calls['count'] == 2  # generation + one repair only
    assert len(result['repair_attempts']) == 1


def test_official_docs_have_only_stable_three_stage_contract():
    root = Path(__file__).resolve().parents[1]
    doc=(root/'COMMON_WORKFLOW.md').read_text(encoding='utf-8')
    assert 'scripts\\setup.cmd' in doc
    assert 'scripts\\configure.cmd' in doc
    assert 'scripts\\generate.cmd' in doc
    assert '--capture-auth' in doc
    assert '--feature sampletest' in doc
    assert 'sampletest.spec.ts' in doc
    assert 'TC_HOMEPAGE_001' not in doc


def test_stable_workflow_contract_is_loaded_and_locks_invariants():
    from astra_cli.framework_architecture import load_rules
    rules = load_rules()
    stable = rules['stable_workflow']
    assert stable['normal_workflow']['windows'] == ['scripts/setup.cmd','scripts/configure.cmd','scripts/generate.cmd']
    assert stable['configuration']['runtime_profile'] == '.astraheal/runtime-profile.json'
    assert stable['configuration']['auth_storage_state'] == '.astraheal/auth/default.storage-state.json'
    assert stable['naming']['default_spec_name_source'] == '--feature'
    assert stable['naming']['scenario_id_must_not_be_spec_filename'] is True
    assert stable['execution']['redundant_playwright_list_before_live_run'] is False
    assert stable['execution']['max_ai_repair_attempts'] == 1
    assert stable['console']['compact_summary_only'] is True
