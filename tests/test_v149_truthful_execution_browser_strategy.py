from __future__ import annotations

import json
from pathlib import Path

from astra_cli.execution_outcome import parse_playwright_report
from astra_cli.runtime_profile import configure_profile, runtime_context
from astra_cli.console_output import emit_generation_handoff
from astra_cli import architecture_codegen as ac


def _report(path: Path, status: str, *, annotation: str = '', error: str = '') -> None:
    test = {
        'expectedStatus': 'skipped' if status == 'skipped' else 'passed',
        'status': status,
        'annotations': ([{'type':'skip','description':annotation}] if annotation else []),
        'results': [{'status': status, 'errors': ([{'message':error}] if error else []),
                     'annotations': ([{'type':'skip','description':annotation}] if annotation else [])}],
    }
    data = {'suites':[{'specs':[{'title':'case','file':'generated/case.spec.ts','tests':[test]}]}]}
    path.write_text(json.dumps(data), encoding='utf-8')


def test_truthful_playwright_outcome_does_not_treat_all_skipped_as_pass(tmp_path: Path):
    p = tmp_path / 'results.json'
    reason = 'No database-backed no-DE customer was provided. Set RACTEST_NO_DE_CUSTOMER_NAME.'
    _report(p, 'skipped', annotation=reason)
    out = parse_playwright_report(p)
    assert out['status'] == 'SKIPPED'
    assert out['passed'] == 0 and out['skipped_count'] == 1 and out['executed'] == 0
    assert reason in out['reason']


def test_truthful_playwright_outcome_pass_and_fail(tmp_path: Path):
    p = tmp_path / 'pass.json'; _report(p, 'passed')
    assert parse_playwright_report(p)['status'] == 'PASS'
    f = tmp_path / 'fail.json'; _report(f, 'failed', error='Timeout waiting for Save')
    failed = parse_playwright_report(f)
    assert failed['status'] == 'FAIL' and 'Timeout waiting for Save' in failed['reason']


def test_console_prints_skipped_separately_with_exact_reason(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    payload = {
        'ok': False, 'framework_path': str(tmp_path),
        'runtime_execution': {'ok': None, 'skipped': True, 'execution_status': 'SKIPPED',
                              'passed_count': 0, 'failed_count': 0, 'skipped_count': 1,
                              'skip_reason': 'Required customer test data was not available.'},
        'attempted_changed_files': ['tests/generated/ractest.spec.ts'],
        'rollback': {'performed': False, 'pending': True, 'command': f'scripts\\rollback.cmd --framework "{tmp_path}"'},
    }
    code = emit_generation_handoff(payload, str(tmp_path / 'audit.json'), 'ractest')
    out = capsys.readouterr().out
    assert code == 1
    assert 'Status     : SKIPPED - FILES RETAINED' in out
    assert 'Execution  : SKIPPED' in out
    assert 'Tests      : 0 passed, 0 failed, 1 skipped' in out
    assert 'Reason     : Required customer test data was not available.' in out


def test_standard_browser_strategy_preserves_v148_runtime_behavior(tmp_path: Path):
    root = tmp_path / 'repo'; root.mkdir()
    saved = configure_profile(root, base_url='https://example.com')
    assert saved['ok'] is True
    ctx = runtime_context(root)
    assert ctx['browser']['strategy'] == 'standard'
    assert ctx['codex_env']['PLAYWRIGHT_MCP_HEADLESS'] == 'true'
    assert 'PLAYWRIGHT_MCP_BROWSER' not in ctx['codex_env']
    assert 'PLAYWRIGHT_MCP_CDP_ENDPOINT' not in ctx['codex_env']


def test_chrome_strategy_persists_and_drives_mcp_and_spec_channel(tmp_path: Path):
    root = tmp_path / 'repo'; root.mkdir()
    saved = configure_profile(root, base_url='https://www.hilton.com/', browser_strategy='chrome')
    assert saved['ok'] is True
    profile = json.loads((root / '.astraheal/runtime-profile.json').read_text(encoding='utf-8'))
    assert profile['browser']['strategy'] == 'chrome'
    assert profile['browser']['channel'] == 'chrome'
    ctx = runtime_context(root)
    assert ctx['codex_env']['PLAYWRIGHT_MCP_BROWSER'] == 'chrome'
    assert ctx['codex_env']['PLAYWRIGHT_MCP_HEADLESS'] == 'false'
    assert ctx['codex_env']['PLAYWRIGHT_MCP_USER_DATA_DIR'].endswith('.astraheal/browser-profile')

    (root / 'tests/generated').mkdir(parents=True)
    spec = root / 'tests/generated/hilton.spec.ts'
    spec.write_text("import { test } from '@playwright/test';\ntest('x', async ({ page }) => { await page.goto('https://www.hilton.com/'); });\n", encoding='utf-8')
    result = ac._ensure_execution_browser_channel(root, ['tests/generated/hilton.spec.ts'],
        {'runtime': {'browser': ctx['browser']}})
    assert result['applied'] is True
    text = spec.read_text(encoding='utf-8')
    assert "test.use({ channel: 'chrome' });" in text


def test_cdp_strategy_is_opt_in_and_keeps_standard_workflow_unchanged(tmp_path: Path):
    root = tmp_path / 'repo'; root.mkdir()
    saved = configure_profile(root, base_url='https://www.hilton.com/', browser_strategy='cdp', cdp_endpoint='http://127.0.0.1:9222')
    assert saved['ok'] is True
    ctx = runtime_context(root)
    assert ctx['browser']['strategy'] == 'cdp'
    assert ctx['codex_env']['PLAYWRIGHT_MCP_CDP_ENDPOINT'] == 'http://127.0.0.1:9222'
    assert 'PLAYWRIGHT_MCP_HEADLESS' not in ctx['codex_env']


def test_cli_configure_accepts_optional_browser_strategy_without_changing_normal_flags():
    from astra_cli.cli import build
    parser = build()
    normal = parser.parse_args(['configure','--framework','C:/repo','--base-url','https://example.com'])
    assert normal.browser_strategy == 'standard' and normal.cdp_endpoint == ''
    chrome = parser.parse_args(['configure','--framework','C:/repo','--base-url','https://www.hilton.com/','--browser-strategy','chrome'])
    assert chrome.browser_strategy == 'chrome'
    cdp = parser.parse_args(['configure','--framework','C:/repo','--base-url','https://www.hilton.com/','--browser-strategy','cdp','--cdp-endpoint','http://127.0.0.1:9222'])
    assert cdp.browser_strategy == 'cdp' and cdp.cdp_endpoint.endswith(':9222')
