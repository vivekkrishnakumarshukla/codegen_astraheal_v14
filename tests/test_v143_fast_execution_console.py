from pathlib import Path


def test_fast_live_validation_skips_redundant_playwright_list(tmp_path, monkeypatch):
    from astra_cli import architecture_codegen as ac
    root = tmp_path / 'repo'; (root / 'tests').mkdir(parents=True)
    spec = root / 'tests' / 'x.spec.ts'; spec.write_text("import { test } from '@playwright/test'; test('x', async()=>{});", encoding='utf-8')
    called = {'list': 0}
    monkeypatch.setattr(ac, '_normalize_playwright_test_identity', lambda *a, **k: {'ok': True})
    monkeypatch.setattr(ac, '_validate_playwright_test_identity', lambda *a, **k: {'ok': True})
    monkeypatch.setattr(ac, '_playwright_list', lambda *a, **k: called.__setitem__('list', called['list'] + 1) or {'ok': True})
    result = ac._runner_validation(root, ['tests/x.spec.ts'], {'runner_mode':'playwright_test','requested_output_mode':'playwright'}, fast_live_execution=True)
    assert result['ok'] is True
    assert called['list'] == 0
    assert result['checks']['playwright_list']['skipped'] is True


def test_browser_prepare_uses_framework_cache(tmp_path, monkeypatch):
    import astra_cli.runtime_preflight as rp
    root = tmp_path / 'repo'; (root / 'node_modules' / '.bin').mkdir(parents=True)
    (root / 'node_modules' / '.bin' / 'playwright').write_text('', encoding='utf-8')
    monkeypatch.setattr(rp, '_installed_package_version', lambda *a, **k: '1.62.0')
    calls = {'run': 0}
    monkeypatch.setattr(rp, 'run', lambda *a, **k: calls.__setitem__('run', calls['run'] + 1) or {'ok':True,'returncode':0,'stdout':'','stderr':''})
    first = rp.install_framework_browsers(root, browsers=['chromium'])
    second = rp.install_framework_browsers(root, browsers=['chromium'])
    assert first['ok'] is True and first['cached'] is False
    assert second['ok'] is True and second['cached'] is True
    assert calls['run'] == 1


def test_generation_console_is_compact_and_writes_full_artifact(tmp_path, monkeypatch, capsys):
    from astra_cli import console_output as co
    monkeypatch.setattr(co, 'ARTIFACTS', tmp_path / 'agent-artifacts')
    payload = {'schema':'astraheal.agent-handoff/v1','kind':'astra.codegen','feature':'home','framework_path':str(tmp_path/'fw'),'payload':{
        'ok':True,'changed_files':['tests/a.spec.ts'],'runtime_execution':{'ok':True,'checks':{'playwright_run':{'stdout':'VERY_HEAVY_METADATA'}}},
        'architecture_profile':{'huge':'X'*10000},'repair_attempts':[]}}
    out = tmp_path / 'handoff.json'
    rc = co.emit_generation_handoff(payload, str(out), 'home')
    text = capsys.readouterr().out
    assert rc == 0
    assert 'Status     : PASS' in text
    assert 'VERY_HEAVY_METADATA' not in text
    assert 'X'*100 not in text
    assert out.exists()
    assert 'VERY_HEAVY_METADATA' in out.read_text(encoding='utf-8')
