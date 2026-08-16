from pathlib import Path
import json

from astra_cli.cli import build
from astra_cli.console_output import emit_generation_handoff
from astra_cli.manual_rollback import rollback_pending


def test_cli_exposes_explicit_rollback_only_as_exceptional_action():
    parser = build()
    args = parser.parse_args(['rollback', '--framework', 'C:/repo'])
    assert args.framework == 'C:/repo'


def test_manual_rollback_restores_non_git_backup(tmp_path: Path):
    root = tmp_path / 'repo'; root.mkdir()
    (root / '.astraheal').mkdir()
    backup = root / '.aiqa-history' / 'backups' / 'architecture-codex' / 'x'
    (backup / 'pages').mkdir(parents=True)
    (backup / 'pages' / 'Page.ts').write_text('OLD', encoding='utf-8')
    (root / 'pages').mkdir(); (root / 'pages' / 'Page.ts').write_text('NEW', encoding='utf-8')
    (root / 'tests').mkdir(); (root / 'tests' / 'sample.spec.ts').write_text('GENERATED', encoding='utf-8')
    manifest = {
        'snapshot_mode': 'conservative_backup', 'backup_dir': str(backup),
        'created_files': ['tests/sample.spec.ts'], 'modified_files': ['pages/Page.ts'],
        'pre_existing_dirty_files': [],
    }
    (root / '.astraheal' / 'pending-rollback.json').write_text(json.dumps(manifest), encoding='utf-8')
    result = rollback_pending(str(root))
    assert result['ok'] is True
    assert (root / 'pages' / 'Page.ts').read_text(encoding='utf-8') == 'OLD'
    assert not (root / 'tests' / 'sample.spec.ts').exists()
    assert not (root / '.astraheal' / 'pending-rollback.json').exists()


def test_failed_console_says_files_retained_and_prompts_manual_rollback(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    payload = {
        'ok': False, 'framework_path': str(tmp_path),
        'runtime_execution': {'ok': False},
        'attempted_changed_files': ['tests/generated/sample.spec.ts'],
        'failure_reasons': ['Locator getByRole(button, Save) matched 2 elements.'],
        'rollback': {'performed': False, 'pending': True, 'command': f'scripts\\rollback.cmd --framework "{tmp_path}"'},
    }
    code = emit_generation_handoff(payload, str(tmp_path / 'audit.json'), 'sample')
    out = capsys.readouterr().out
    assert code == 1
    assert 'FAILED - FILES RETAINED' in out
    assert 'Rollback   : NOT performed' in out
    assert 'Locator getByRole' in out
    assert 'scripts\\rollback.cmd' in out
