from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


def _simple_plan():
    return {
        'feature': 'sampletest',
        'framework_family': 'simple_playwright',
        'framework_flavor': 'simple',
        'runner_mode': 'playwright_test',
        'requested_output_mode': 'playwright',
        'module': '',
        'fixture_import': '@playwright/test',
        'framework_contract': {
            'architecture': 'simple', 'runner_mode': 'playwright_test',
            'expected_spec_root': 'tests/generated', 'page_roots': [], 'locator_roots': [],
        },
        'generation_naming': {
            'spec_stem': 'sampletest', 'expected_spec_path': 'tests/generated/sampletest.spec.ts',
            'spec_filename': 'sampletest.spec.ts', 'group_all_scenarios_in_one_spec': True,
        },
        'scenario_plans': [
            {'scenario_id': 'TC1', 'title': 'Open home', 'analog_spec_candidates': [], 'steps': [
                {'step_index': 1, 'action': 'navigate', 'target': 'home', 'decision': 'browser_ground_then_add_locator_and_method',
                 'top_method_candidates': [{'path':'pages/Bad.ts','name':'bad','score':-1},{'path':'pages/Home.ts','name':'openHome','score':9}],
                 'top_locator_candidates': [{'path':'pages/Bad.ts','name':'badLocator','score':-5},{'path':'pages/Home.ts','name':'home','score':7}]}
            ]}
        ],
    }


def test_compact_codex_prompt_drops_negative_candidates_and_stays_small(tmp_path):
    from astra_cli.framework_architecture import architecture_prompt
    plan = _simple_plan()
    normalized = {'scenarios':[{'id':'TC1','title':'Open home','steps':[{'index':1,'action':'navigate','target':'home'}],
                                'unexpected_big_blob':'X'*100000}]}
    prompt = architecture_prompt(plan, normalized, allow_foundation_changes=False)
    assert len(prompt) < 30000
    assert 'openHome' in prompt
    assert 'badLocator' not in prompt
    assert 'unexpected_big_blob' not in prompt


def test_codex_event_stream_summarizer_is_concise():
    from astra_cli.common import _codex_event_summary
    assert 'session' in _codex_event_summary(json.dumps({'type':'thread.started'})).lower()
    assert 'playwright mcp' in _codex_event_summary(json.dumps({'type':'item.started','item':{'type':'mcp_tool_call','name':'browser_snapshot'}})).lower()
    assert 'source' in _codex_event_summary(json.dumps({'type':'item.completed','item':{'type':'file_change','name':'patch'}})).lower()
    assert _codex_event_summary('not-json-noise') == ''


def test_run_streaming_captures_output_without_requiring_console_dump(tmp_path):
    from astra_cli.common import run_streaming
    script = tmp_path / 'emit.py'
    script.write_text("import sys,time\nprint('one', flush=True)\nprint('warn', file=sys.stderr, flush=True)\ntime.sleep(.05)\nprint('two', flush=True)\n", encoding='utf-8')
    out=[]; err=[]
    r = run_streaming([os.sys.executable, str(script)], cwd=tmp_path, timeout=5,
                      on_stdout_line=lambda x: out.append(x.strip()), on_stderr_line=lambda x: err.append(x.strip()))
    assert r['ok'] is True
    assert out == ['one','two']
    assert err == ['warn']
    assert 'one' in r['stdout'] and 'warn' in r['stderr']
    assert r['elapsed_seconds'] >= 0


def test_clean_git_snapshot_avoids_full_repository_hash_and_backup(tmp_path, monkeypatch):
    from astra_cli import architecture_codegen as ac
    root = tmp_path / 'repo'; root.mkdir()
    subprocess.run(['git','init','-q'], cwd=root, check=True)
    subprocess.run(['git','config','user.email','test@example.com'], cwd=root, check=True)
    subprocess.run(['git','config','user.name','Test'], cwd=root, check=True)
    (root/'tests/generated').mkdir(parents=True)
    (root/'package.json').write_text('{}', encoding='utf-8')
    (root/'keep.ts').write_text('export const keep = 1;\n', encoding='utf-8')
    subprocess.run(['git','add','.'], cwd=root, check=True)
    subprocess.run(['git','commit','-qm','base'], cwd=root, check=True)
    plan=_simple_plan()

    def fake_codex(prompt, *, cwd, codex_env=None):
        (cwd/'tests/generated/sampletest.spec.ts').write_text("import { test } from '@playwright/test';\ntest('x', async()=>{});\n", encoding='utf-8')
        return {'ok': True, 'stdout':'', 'stderr':'', 'elapsed_seconds':0.01}
    monkeypatch.setattr(ac, '_codex_generate_call', fake_codex)
    monkeypatch.setattr(ac, 'validate_changed_paths', lambda *a, **k: {'ok':True,'violations':[],'warnings':[]})
    monkeypatch.setattr(ac, '_runner_execute', lambda *a, **k: {'ok':True,'checks':{'playwright_run':{'ok':True}}})
    monkeypatch.setattr(ac, '_tracked_files_with_meta', lambda *_: (_ for _ in ()).throw(AssertionError('clean Git fast path must not hash entire repo')))
    monkeypatch.setattr(ac, '_copy_baseline', lambda *_: (_ for _ in ()).throw(AssertionError('clean Git fast path must not copy entire repo')))
    result=ac.generate_with_codex(str(root), plan, {'scenarios':[{'id':'TC1','title':'x','steps':[]}]}, validate=True, require_execution=True)
    assert result['ok'] is True
    assert result['performance']['snapshot_mode'] == 'git_clean_fast'
    assert 'tests/generated/sampletest.spec.ts' in result['changed_files']


def test_clean_git_failure_keeps_changes_until_explicit_rollback(tmp_path, monkeypatch):
    from astra_cli import architecture_codegen as ac
    root = tmp_path / 'repo'; root.mkdir()
    subprocess.run(['git','init','-q'], cwd=root, check=True)
    subprocess.run(['git','config','user.email','test@example.com'], cwd=root, check=True)
    subprocess.run(['git','config','user.name','Test'], cwd=root, check=True)
    (root/'tests/generated').mkdir(parents=True)
    (root/'keep.ts').write_text('ORIGINAL\n', encoding='utf-8')
    subprocess.run(['git','add','.'], cwd=root, check=True)
    subprocess.run(['git','commit','-qm','base'], cwd=root, check=True)
    plan=_simple_plan()
    def fake_codex(prompt, *, cwd, codex_env=None):
        (cwd/'keep.ts').write_text('CHANGED\n', encoding='utf-8')
        (cwd/'tests/generated/sampletest.spec.ts').write_text("import { test } from '@playwright/test';\ntest('x', async()=>{});\n", encoding='utf-8')
        return {'ok': True, 'stdout':'', 'stderr':'', 'elapsed_seconds':0.01}
    monkeypatch.setattr(ac, '_codex_generate_call', fake_codex)
    monkeypatch.setattr(ac, 'validate_changed_paths', lambda *a, **k: {'ok':True,'violations':[],'warnings':[]})
    monkeypatch.setattr(ac, '_runner_execute', lambda *a, **k: {'ok':False,'checks':{'playwright_run':{'ok':False}}})
    result=ac.generate_with_codex(str(root), plan, {'scenarios':[{'id':'TC1'}]}, validate=True, require_execution=True, max_repair_attempts=0)
    assert result['ok'] is False
    assert (root/'keep.ts').read_text(encoding='utf-8') == 'CHANGED\n'
    assert (root/'tests/generated/sampletest.spec.ts').exists()
    assert result['rollback']['performed'] is False
    assert result['rollback']['pending'] is True
    from astra_cli.manual_rollback import rollback_pending
    rb=rollback_pending(str(root))
    assert rb['ok'] is True
    assert (root/'keep.ts').read_text(encoding='utf-8') == 'ORIGINAL\n'
    assert not (root/'tests/generated/sampletest.spec.ts').exists()


def test_dirty_git_repository_keeps_conservative_backup_path(tmp_path, monkeypatch):
    from astra_cli import architecture_codegen as ac
    root = tmp_path / 'repo'; root.mkdir()
    subprocess.run(['git','init','-q'], cwd=root, check=True)
    subprocess.run(['git','config','user.email','test@example.com'], cwd=root, check=True)
    subprocess.run(['git','config','user.name','Test'], cwd=root, check=True)
    (root/'tests/generated').mkdir(parents=True)
    (root/'keep.ts').write_text('BASE\n', encoding='utf-8')
    subprocess.run(['git','add','.'], cwd=root, check=True); subprocess.run(['git','commit','-qm','base'], cwd=root, check=True)
    (root/'keep.ts').write_text('USER DIRTY\n', encoding='utf-8')
    plan=_simple_plan()
    def fake_codex(prompt, *, cwd, codex_env=None):
        (cwd/'tests/generated/sampletest.spec.ts').write_text("import { test } from '@playwright/test';\ntest('x', async()=>{});\n", encoding='utf-8')
        return {'ok':True,'stdout':'','stderr':'','elapsed_seconds':0.01}
    monkeypatch.setattr(ac,'_codex_generate_call',fake_codex)
    monkeypatch.setattr(ac,'validate_changed_paths',lambda *a,**k:{'ok':True,'violations':[],'warnings':[]})
    monkeypatch.setattr(ac,'_runner_execute',lambda *a,**k:{'ok':True,'checks':{'playwright_run':{'ok':True}}})
    result=ac.generate_with_codex(str(root),plan,{'scenarios':[{'id':'TC1'}]},validate=True,require_execution=True)
    assert result['ok'] is True
    assert result['performance']['snapshot_mode'] == 'git_dirty_incremental'
    assert (root/'keep.ts').read_text(encoding='utf-8') == 'USER DIRTY\n'


def test_stable_workflow_locks_streaming_and_single_browser_pass():
    from astra_cli.framework_architecture import load_rules
    stable=load_rules()['stable_workflow']
    assert stable['normal_workflow']['windows'] == ['scripts/setup.cmd','scripts/configure.cmd','scripts/generate.cmd']
    assert stable['performance']['codex_primary_single_browser_intelligence_pass'] is True
    assert stable['performance']['stream_backend_activity'] is True
    assert stable['performance']['clean_git_fast_snapshot'] is True
    assert stable['performance']['full_metadata_after_execution_only'] is True
    assert stable['provider']['primary'] == 'codex_cli'

def test_astraheal_runtime_metadata_does_not_disable_clean_git_fast_path(tmp_path):
    from astra_cli.architecture_codegen import _git_status_paths, _git_tracked_paths
    root=tmp_path/'repo'; root.mkdir()
    subprocess.run(['git','init','-q'],cwd=root,check=True)
    subprocess.run(['git','config','user.email','test@example.com'],cwd=root,check=True)
    subprocess.run(['git','config','user.name','Test'],cwd=root,check=True)
    (root/'keep.ts').write_text('x\n',encoding='utf-8')
    subprocess.run(['git','add','.'],cwd=root,check=True); subprocess.run(['git','commit','-qm','base'],cwd=root,check=True)
    (root/'.astraheal').mkdir(); (root/'.astraheal/runtime-profile.json').write_text('{}\n',encoding='utf-8')
    assert _git_status_paths(root) == set()
    assert _git_tracked_paths(root) == {'keep.ts'}
