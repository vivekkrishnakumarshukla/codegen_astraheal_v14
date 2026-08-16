from pathlib import Path

from astra_cli.cli import build
from astra_cli.runtime_profile import runtime_context


def test_generate_defaults_to_no_visible_browser():
    parser = build()
    args = parser.parse_args([
        'generate', '--framework', 'repo', '--source', 'cases.xlsx', '--feature', 'login', '--base-url', 'https://qa.example.test'
    ])
    assert args.show_browser is False
    assert args.capture_auth is False


def test_generate_accepts_runtime_config_directly():
    parser = build()
    args = parser.parse_args([
        'generate', '--framework', 'repo', '--source', 'cases.xlsx', '--feature', 'login',
        '--base-url', 'https://qa.example.test', '--route', 'login=/login', '--capture-auth'
    ])
    assert args.base_url == 'https://qa.example.test'
    assert args.route == ['login=/login']
    assert args.capture_auth is True


def test_codex_playwright_mcp_is_forced_headless(tmp_path: Path):
    root = tmp_path / 'repo'
    root.mkdir()
    ctx = runtime_context(root, base_url_override='https://qa.example.test')
    assert ctx['ok'] is True
    assert ctx['codex_env']['PLAYWRIGHT_MCP_HEADLESS'] == 'true'


def test_setup_is_single_command_and_configures_headless_mcp():
    root = Path(__file__).resolve().parents[1]
    setup = (root / 'scripts' / 'setup.cmd').read_text(encoding='utf-8')
    assert 'configure-mcp --headless' in setup
    assert 'pip install --upgrade pip' not in setup
    assert 'scripts\\configure.cmd' in setup
    assert 'scripts\\generate.cmd' in setup
