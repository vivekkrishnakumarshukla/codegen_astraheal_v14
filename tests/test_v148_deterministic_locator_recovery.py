from __future__ import annotations

import hashlib
from pathlib import Path

from astra_cli.failure_diagnostics import classify_execution_failure
from qa_pipeline.agentic.functional_walkthrough import (
    _DOM_SNAPSHOT_SCRIPT,
    _verified_locator_for_element,
    locator_expression,
    locator_from_element,
)


def test_v148_preserves_normal_script_contract_from_v147_with_only_setup_banner_refresh():
    root = Path(__file__).resolve().parents[1]
    expected_exact = {
        'scripts/configure.cmd': 'feb68c4ac0cc9b431b556a5d7ea7e25138c2a12979051182bdce491adc318b79',
        'scripts/generate.cmd': '332cd599a9138f8a3a3aa702b1b43587f6b8cef42279ffdd4eb6d92ec0def343',
        'scripts/rollback.cmd': 'f8fa42875b097b1a212e68ddc02723ee789b70fa4346b06e5d8e8c25658c30a9',
    }
    for rel, digest in expected_exact.items():
        assert hashlib.sha256((root / rel).read_bytes()).hexdigest() == digest
    setup = (root / 'scripts/setup.cmd').read_text(encoding='utf-8', errors='ignore')
    assert 'AstraHeal Codegen v1.4.14 - ONE TIME SETUP' in setup
    assert 'pip install --disable-pip-version-check -e .' in setup
    assert 'npm install -g @openai/codex' in setup
    assert 'configure-mcp --headless' in setup
    assert 'playwright install chromium' in setup
    assert 'generated-playwright' in setup and 'npm install' in setup


def test_duplicate_semantic_locator_is_scoped_to_stable_parent_and_actionability_proven():
    element = {
        'element_id': 'f0:el-2', 'dom_marker': 'el-2', 'tag': 'button', 'role': 'button',
        'accessible_name': 'Add to cart', 'text': 'Add to cart', 'visible': True,
        'ancestor_testid': 'product-card-2', 'ancestor_role': 'article', 'ancestor_text': 'Blue laptop Add to cart',
        'frame_is_main': True,
    }
    bundle = locator_from_element(element)
    assert any(x['strategy'] == 'scoped_testid' for x in bundle['all_candidates'])

    class FakeLocator:
        def __init__(self, markers): self.markers = list(markers)
        def count(self): return len(self.markers)
        def evaluate_all(self, _script): return self.markers
        def scroll_into_view_if_needed(self, timeout=0): return None
        def is_visible(self): return True
        def is_enabled(self): return True
        def click(self, timeout=0, trial=False): assert trial is True
        def get_by_role(self, role, name, exact=False): return FakeLocator(['el-2'])
        def filter(self, has_text=None): return self

    class FakePage:
        frames = []
        main_frame = object()
        def get_by_role(self, role, name=None, exact=False): return FakeLocator(['el-1', 'el-2'])
        def get_by_test_id(self, value):
            if value == 'product-card-2': return FakeLocator(['parent'])
            return FakeLocator([])
        def locator(self, value): return FakeLocator(['parent'])
        def get_by_label(self, value, exact=False): return FakeLocator([])
        def get_by_placeholder(self, value, exact=False): return FakeLocator([])
        def get_by_alt_text(self, value, exact=False): return FakeLocator([])
        def get_by_title(self, value, exact=False): return FakeLocator([])
        def get_by_text(self, value, exact=False): return FakeLocator([])

    approved = _verified_locator_for_element(FakePage(), bundle, 'el-2', action='click')
    assert approved['ok'] is True
    assert approved['strategy'] == 'scoped_testid'
    assert "getByTestId(\"product-card-2\")" in approved['playwright_expression']
    assert '.getByRole("button"' in approved['playwright_expression']
    row = next(x for x in approved['validation'] if x['strategy'] == 'scoped_testid')
    assert row['count'] == 1 and row['matches_selected'] is True and row['actionable'] is True


def test_unstable_iframe_without_durable_selector_is_not_persisted():
    loc = {
        'strategy': 'role', 'role': 'button', 'value': 'Continue', 'exact': True,
        'frame_is_main': False, 'frame_url': 'https://idp.example/frame', 'frame_selector': '',
    }
    assert locator_expression(loc) == ''
    loc['frame_selector'] = 'iframe[name="identity"]'
    assert locator_expression(loc).startswith('page.frameLocator(')


def test_dom_snapshot_and_dynamic_crawler_are_frame_shadow_and_scroll_aware():
    # Python deterministic walkthrough snapshot: attached controls + open shadow roots + ancestor scope.
    assert 'shadowRoot' in _DOM_SNAPSHOT_SCRIPT
    assert 'ancestor_testid' in _DOM_SNAPSHOT_SCRIPT
    assert 'data-astraheal-walkthrough-id' in _DOM_SNAPSHOT_SCRIPT
    root = Path(__file__).resolve().parents[1]
    crawler = (root / 'generated-playwright/scripts/crawlDynamicPage.ts').read_text(encoding='utf-8')
    for token in ('page.frames()', 'shadowRoot', "arg('storage-state'", 'scrollTop = el.scrollHeight', "state.max*.33", "state.max*.66"):
        assert token in crawler


def test_simple_failure_diagnostics_are_operator_friendly():
    strict = classify_execution_failure({'ok': False, 'checks': {'playwright_run': {'stderr': "strict mode violation: getByRole('button', { name: 'Save' }) resolved to 2 elements"}}})
    assert strict['category'] == 'locator_not_unique'
    assert strict['locator_related'] is True
    assert 'matched 2 elements' in strict['simple_reason']
    assert 'scope it' in strict['suggested_fix']

    timeout = classify_execution_failure({'ok': False, 'stderr': "Timeout 30000ms exceeded while waiting for locator getByText('Forms')"})
    assert timeout['category'] == 'locator_timeout'
    assert 'route/state' in timeout['suggested_fix']


def test_locator_failure_runs_deterministic_regrounding_before_single_codex_repair(tmp_path, monkeypatch):
    from astra_cli import architecture_codegen as ac
    import qa_pipeline.agentic.browser_grounded_generation as bg

    root = tmp_path / 'repo'; root.mkdir()
    (root / 'tests/generated').mkdir(parents=True)
    prompts = []
    calls = {'codex': 0, 'run': 0, 'ground': 0}

    def fake_codex(prompt, *, cwd, codex_env=None, model=''):
        calls['codex'] += 1; prompts.append(prompt)
        if calls['codex'] == 1:
            (cwd / 'tests/generated/sampletest.spec.ts').write_text(
                "import { test } from '@playwright/test';\ntest('TC1', async ({page}) => { await page.getByRole('button', {name:'Save'}).click(); });\n",
                encoding='utf-8')
        else:
            (cwd / 'tests/generated/sampletest.spec.ts').write_text(
                "import { test } from '@playwright/test';\ntest('TC1', async ({page}) => { await page.getByTestId('card-2').getByRole('button', {name:'Save'}).click(); });\n",
                encoding='utf-8')
        return {'ok': True, 'elapsed_seconds': 0.01}

    def fake_run(*_a, **_k):
        calls['run'] += 1
        if calls['run'] == 1:
            return {'ok': False, 'checks': {'playwright_run': {'ok': False, 'stderr': "TC1 strict mode violation: getByRole('button', { name: 'Save' }) resolved to 2 elements"}}}
        return {'ok': True, 'checks': {'playwright_run': {'ok': True, 'stdout': '1 passed'}}}

    def fake_ground(**kwargs):
        calls['ground'] += 1
        assert kwargs['scenario_ids'] == ['TC1']
        assert kwargs['headed'] is False
        assert kwargs['provider'] == 'deterministic'
        return {
            'attempted': True, 'ok': True,
            'walkthrough': {'ok': True, 'ready_for_generation': True, 'verified_locator_count': 1, 'scenarios': [{
                'scenario_id': 'TC1', 'title': 'Save record', 'ok': True, 'status': 'completed', 'steps': [{
                    'step_index': 1, 'original_step': 'Click Save', 'action': 'click', 'status': 'verified',
                    'locator': {'ok': True, 'strategy': 'scoped_testid', 'role': 'button', 'value': 'Save',
                                'scope_value': 'card-2', 'stability_score': 100,
                                'playwright_expression': 'page.getByTestId("card-2").getByRole("button", { name: "Save", exact: true })',
                                'approval': {'approved': True},
                                'validation': [{'strategy':'scoped_testid','value':'Save','scope_value':'card-2','count':1,'matches_selected':True,'visible':True,'enabled':True,'actionable':True,'approved':True}]}
                }]
            }]},
        }

    monkeypatch.setattr(ac, '_codex_generate_call', fake_codex)
    monkeypatch.setattr(ac, '_runner_execute', fake_run)
    monkeypatch.setattr(ac, 'validate_changed_paths', lambda *a, **k: {'ok': True, 'violations': [], 'warnings': []})
    monkeypatch.setattr(bg, 'ground_testcases_for_generation', fake_ground)

    plan = {
        'feature': 'sampletest', 'framework_family': 'simple_playwright', 'runner_mode': 'playwright_test',
        'requested_output_mode': 'playwright', 'fixture_import': '@playwright/test', 'module': '',
        'framework_contract': {'architecture': 'simple', 'runner_mode': 'playwright_test', 'expected_spec_root': 'tests/generated'},
        'generation_naming': {'spec_stem':'sampletest','spec_filename':'sampletest.spec.ts','expected_spec_path':'tests/generated/sampletest.spec.ts'},
        'runtime': {'base_url': 'https://qa.example.com'},
        'browser_grounding_policy': {'enabled': True, 'mode': 'codex_mcp_on_demand'},
    }
    normalized = {'scenarios': [{'id':'TC1','title':'Save record','steps':[{'action':'click','target':'Save'}]}]}
    result = ac.generate_with_codex(str(root), plan, normalized, require_execution=True, max_repair_attempts=1)
    assert result['ok'] is True
    assert calls == {'codex': 2, 'run': 2, 'ground': 1}
    assert result['initial_failure_diagnosis']['category'] == 'locator_not_unique'
    assert result['failure_locator_recovery']['attempted'] is True
    assert 'FAILURE RE-GROUNDING EVIDENCE' in prompts[1]
    assert 'card-2' in prompts[1]
    assert 'Prefer locator chaining/filtering over nth()/positional selectors.' in prompts[1]


def test_non_locator_failure_does_not_pay_for_full_dom_regrounding(tmp_path, monkeypatch):
    from astra_cli import architecture_codegen as ac
    root = tmp_path / 'repo'; root.mkdir()
    diagnosis = ac._run_failure_locator_recovery(
        root=root,
        plan={'feature':'sampletest','runtime':{'base_url':'https://qa.example.com'},'browser_grounding_policy':{'enabled':True}},
        normalized_testcases={'scenarios':[{'id':'TC1'}]},
        execution={'ok':False,'stderr':'Expected: Welcome\nReceived: Dashboard'},
        runtime_env={}, model='',
    )
    assert diagnosis['attempted'] is False
    assert diagnosis['diagnosis']['locator_related'] is False


def test_stable_workflow_locks_new_recovery_without_changing_operator_contract():
    from astra_cli.framework_architecture import load_rules
    stable = load_rules()['stable_workflow']
    assert stable['normal_workflow']['windows'] == ['scripts/setup.cmd','scripts/configure.cmd','scripts/generate.cmd']
    assert stable['configuration']['auth_capture_flag'] == '--capture-auth'
    assert stable['execution']['rollback_after_final_failure'] is False
    assert stable['performance']['deterministic_locator_regrounding_only_after_failure'] is True
    assert stable['performance']['passing_tests_do_not_pay_for_full_dom_sweep'] is True
    assert stable['reliability']['prove_uniqueness_visibility_enabled_actionability'] is True


def test_failed_console_prefers_simple_diagnosis_and_fix(tmp_path, capsys, monkeypatch):
    from astra_cli.console_output import emit_generation_handoff
    monkeypatch.chdir(tmp_path)
    payload = {
        'ok': False, 'framework_path': str(tmp_path), 'runtime_execution': {'ok': False},
        'attempted_changed_files': ['tests/generated/sampletest.spec.ts'],
        'failure_diagnosis': {
            'simple_reason': 'The locator is not unique; it matched 2 elements instead of one.',
            'suggested_fix': 'Scope the Save button to the correct card using a stable parent test id.',
        },
        'rollback': {'performed': False, 'pending': True, 'command': f'scripts\\rollback.cmd --framework "{tmp_path}"'},
    }
    code = emit_generation_handoff(payload, str(tmp_path / 'audit.json'), 'sampletest')
    out = capsys.readouterr().out
    assert code == 1
    assert 'Failure    : The locator is not unique' in out
    assert 'Fix        : Scope the Save button' in out
    assert 'Rollback   : NOT performed' in out
