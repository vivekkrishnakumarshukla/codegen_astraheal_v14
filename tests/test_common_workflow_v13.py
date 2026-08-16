from pathlib import Path
from types import SimpleNamespace

from astra_cli.runtime_profile import configure_profile, runtime_context
from astra_cli.cli import _effective_output_mode


def test_runtime_profile_persists_routes_without_secrets(tmp_path: Path):
    root = tmp_path / 'framework'
    root.mkdir()
    (root / 'package.json').write_text('{"devDependencies":{"@playwright/test":"1.62.0"}}', encoding='utf-8')
    result = configure_profile(root, base_url='https://qa.example.test', routes=['login=/login', 'inventory=/inventory'])
    assert result['ok'] is True
    profile = (root / '.astraheal' / 'runtime-profile.json').read_text(encoding='utf-8')
    assert 'https://qa.example.test/login' in profile
    assert 'https://qa.example.test/inventory' in profile
    assert 'password' not in profile.lower() or 'password_stored' in profile.lower()
    ctx = runtime_context(root)
    assert ctx['routes']['login'] == 'https://qa.example.test/login'
    assert 'ASTRAHEAL_ROUTE_INVENTORY' in ctx['execution_env']


def test_auto_output_is_runner_adaptive():
    feature_args = SimpleNamespace(bdd_output='auto', source='test.feature', source_mode='auto')
    xlsx_args = SimpleNamespace(bdd_output='auto', source='test.xlsx', source_mode='auto')
    assert _effective_output_mode(feature_args, {'runner_mode': 'cucumber_js'}) == 'cucumber'
    assert _effective_output_mode(feature_args, {'runner_mode': 'hybrid'}) == 'cucumber'
    assert _effective_output_mode(xlsx_args, {'runner_mode': 'hybrid'}) == 'playwright'
    assert _effective_output_mode(feature_args, {'runner_mode': 'playwright_test'}) == 'playwright'


def _simple_plan(root: Path):
    return {
        'feature': 'home', 'framework_path': str(root), 'framework_family': 'simple_playwright',
        'framework_flavor': 'simple', 'runner_mode': 'playwright_test', 'module': '',
        'requested_output_mode': 'playwright',
        'framework_contract': {'architecture': 'simple', 'runner_mode': 'playwright_test', 'spec_root': 'tests', 'page_roots': [], 'locator_roots': []},
    }


def test_architecture_codegen_repairs_live_execution_before_keep(tmp_path: Path, monkeypatch):
    from astra_cli import architecture_codegen
    root = tmp_path / 'repo'; (root / 'tests').mkdir(parents=True)
    (root / 'package.json').write_text('{"devDependencies":{"@playwright/test":"1.62.0"}}', encoding='utf-8')
    calls = {'codex': 0, 'run': 0}

    def fake_codex(prompt, *, cwd, sandbox, **kwargs):
        calls['codex'] += 1
        spec = Path(cwd) / 'tests' / 'generated.spec.ts'
        spec.write_text("import { test, expect } from '@playwright/test';\ntest('x', async ({ page }) => { await page.goto('/'); await expect(page).toHaveTitle(/Example/); });\n", encoding='utf-8')
        return {'ok': True, 'returncode': 0, 'stdout': '{}', 'stderr': ''}

    def fake_validation(root, changed, plan, **kwargs):
        return {'ok': True, 'checks': {'playwright_list': {'ok': True}}}

    def fake_execute(root, changed, plan, runtime_env=None):
        calls['run'] += 1
        return {'ok': calls['run'] >= 2, 'checks': {'playwright_run': {'ok': calls['run'] >= 2, 'stderr': 'locator failed' if calls['run'] == 1 else ''}}}

    monkeypatch.setattr(architecture_codegen, 'codex_exec', fake_codex)
    monkeypatch.setattr(architecture_codegen, '_runner_validation', fake_validation)
    monkeypatch.setattr(architecture_codegen, '_runner_execute', fake_execute)
    result = architecture_codegen.generate_with_codex(str(root), _simple_plan(root), {'scenarios': []}, validate=True, require_execution=True)
    assert result['ok'] is True
    assert result['runtime_execution']['ok'] is True
    assert len(result['repair_attempts']) == 1
    assert calls['codex'] == 2
    assert (root / 'tests' / 'generated.spec.ts').exists()


def test_architecture_codegen_keeps_failed_files_until_user_rolls_back(tmp_path: Path, monkeypatch):
    from astra_cli import architecture_codegen
    root = tmp_path / 'repo'; (root / 'tests').mkdir(parents=True)
    (root / 'package.json').write_text('{"devDependencies":{"@playwright/test":"1.62.0"}}', encoding='utf-8')

    def fake_codex(prompt, *, cwd, sandbox, **kwargs):
        (Path(cwd) / 'tests' / 'generated.spec.ts').write_text("import { test } from '@playwright/test';\ntest('x', async () => {});\n", encoding='utf-8')
        return {'ok': True, 'returncode': 0, 'stdout': '{}', 'stderr': ''}

    monkeypatch.setattr(architecture_codegen, 'codex_exec', fake_codex)
    monkeypatch.setattr(architecture_codegen, '_runner_validation', lambda *a, **k: {'ok': True, 'checks': {'playwright_list': {'ok': True}}})
    monkeypatch.setattr(architecture_codegen, '_runner_execute', lambda *a, **k: {'ok': False, 'checks': {'playwright_run': {'ok': False, 'stderr': 'still failing'}}})
    result = architecture_codegen.generate_with_codex(str(root), _simple_plan(root), {'scenarios': []}, validate=True, require_execution=True, max_repair_attempts=1)
    assert result['ok'] is False
    assert result['rollback'] is not None
    assert (root / 'tests' / 'generated.spec.ts').exists()
    assert result['rollback']['performed'] is False
    assert result['rollback']['pending'] is True
    from astra_cli.manual_rollback import rollback_pending
    rb = rollback_pending(str(root))
    assert rb['ok'] is True
    assert not (root / 'tests' / 'generated.spec.ts').exists()


def test_codex_payload_redacts_runtime_credentials():
    from astra_cli.cli import _codex_safe_payload
    ctx = {'execution_env': {'ASTRAHEAL_APP_USERNAME': 'qa.user@example.com', 'ASTRAHEAL_APP_PASSWORD': 'VerySecret123!'}}
    payload = {'steps': [{'target': 'Login with qa.user@example.com and VerySecret123!', 'password': 'VerySecret123!'}]}
    cleaned = _codex_safe_payload(payload, ctx)
    text = str(cleaned)
    assert 'VerySecret123!' not in text
    assert 'qa.user@example.com' not in text
    assert 'REDACTED_RUNTIME_SECRET' in text
