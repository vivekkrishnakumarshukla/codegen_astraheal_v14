from pathlib import Path

from astra_cli.cli import build
from astra_cli import runtime_profile


def test_official_configure_is_first_class_command():
    parser = build()
    args = parser.parse_args([
        'configure', '--framework', 'repo', '--base-url', 'https://qa.example.test'
    ])
    assert args.framework == 'repo'
    assert args.capture_auth is False


def test_login_required_configure_accepts_capture_auth():
    parser = build()
    args = parser.parse_args([
        'configure', '--framework', 'repo', '--base-url', 'https://qa.example.test', '--capture-auth'
    ])
    assert args.capture_auth is True


def test_login_free_configuration_saves_profile_without_storage_state(tmp_path: Path):
    root = tmp_path / 'framework'; root.mkdir()
    result = runtime_profile.configure_profile(root, base_url='https://qa.example.test', routes=['home=/home'])
    assert result['ok'] is True
    profile = root / '.astraheal' / 'runtime-profile.json'
    state = root / '.astraheal' / 'auth' / 'default.storage-state.json'
    assert profile.exists()
    assert not state.exists()
    loaded = runtime_profile.load_profile(root)
    assert loaded['base_url'] == 'https://qa.example.test'
    assert loaded['routes']['home'] == 'https://qa.example.test/home'
    assert loaded['auth']['storage_state'] == ''


def test_login_required_configuration_persists_storage_state_path(tmp_path: Path, monkeypatch):
    root = tmp_path / 'framework'; root.mkdir()
    state = root / '.astraheal' / 'auth' / 'default.storage-state.json'

    def fake_capture(framework, base_url, profile_name='default'):
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text('{"cookies":[],"origins":[]}', encoding='utf-8')
        return {'ok': True, 'storage_state': str(state), 'message': 'saved'}

    monkeypatch.setattr(runtime_profile, 'capture_auth_state', fake_capture)
    result = runtime_profile.configure_profile(root, base_url='https://qa.example.test', capture_auth=True)
    assert result['ok'] is True
    loaded = runtime_profile.load_profile(root)
    assert loaded['auth']['storage_state'] == str(state)
    assert state.exists()
    gitignore = (root / '.gitignore').read_text(encoding='utf-8')
    assert '.astraheal/auth/' in gitignore


def test_dedicated_normal_workflow_scripts_exist():
    root = Path(__file__).resolve().parents[1]
    for name in ('setup.cmd', 'configure.cmd', 'generate.cmd'):
        assert (root / 'scripts' / name).exists(), name
    assert 'astra_cli.cli configure %*' in (root / 'scripts' / 'configure.cmd').read_text(encoding='utf-8')
    assert 'astra_cli.cli generate %*' in (root / 'scripts' / 'generate.cmd').read_text(encoding='utf-8')


def test_common_workflow_restores_setup_configure_generate_contract():
    root = Path(__file__).resolve().parents[1]
    doc = (root / 'COMMON_WORKFLOW.md').read_text(encoding='utf-8')
    assert 'scripts\\setup.cmd' in doc
    assert 'scripts\\configure.cmd' in doc
    assert '--capture-auth' in doc
    assert '.astraheal\\auth\\default.storage-state.json' in doc
    assert '.astraheal\\runtime-profile.json' in doc
    assert 'scripts\\generate.cmd' in doc
