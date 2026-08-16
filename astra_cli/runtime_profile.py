from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from .common import run, write_json

PROFILE_DIR = '.astraheal'
PROFILE_FILE = 'runtime-profile.json'
AUTH_DIR = 'auth'
SERVICE_PREFIX = 'AstraHealAI-Codegen'


def _root(framework: str | Path) -> Path:
    return Path(framework).expanduser().resolve()


def profile_path(framework: str | Path) -> Path:
    return _root(framework) / PROFILE_DIR / PROFILE_FILE


def auth_dir(framework: str | Path) -> Path:
    return _root(framework) / PROFILE_DIR / AUTH_DIR


def _service(framework: str | Path, profile_name: str = 'default') -> str:
    digest = hashlib.sha256(str(_root(framework)).lower().encode('utf-8')).hexdigest()[:16]
    return f'{SERVICE_PREFIX}:{digest}:{profile_name}'


def _route_env_name(name: str) -> str:
    clean = re.sub(r'[^A-Z0-9]+', '_', str(name or '').upper()).strip('_') or 'ROUTE'
    return f'ASTRAHEAL_ROUTE_{clean}'


def _normalise_url(base_url: str, value: str) -> str:
    value = str(value or '').strip()
    if not value:
        return ''
    if urlparse(value).scheme:
        return value
    return urljoin(base_url.rstrip('/') + '/', value.lstrip('/')) if base_url else value


def parse_routes(items: list[str] | None, base_url: str = '') -> dict[str, str]:
    routes: dict[str, str] = {}
    for raw in items or []:
        text = str(raw or '').strip()
        if not text:
            continue
        if '=' in text:
            name, value = text.split('=', 1)
        else:
            value = text
            path = urlparse(value).path.rstrip('/')
            name = Path(path).name or f'route{len(routes)+1}'
        name = re.sub(r'[^a-zA-Z0-9_-]+', '-', name.strip()).strip('-') or f'route{len(routes)+1}'
        routes[name] = _normalise_url(base_url, value)
    return routes


def _ensure_gitignore(root: Path) -> None:
    path = root / '.gitignore'
    entries = ['.astraheal/auth/', '.astraheal/secrets/']
    current = path.read_text(encoding='utf-8', errors='replace') if path.exists() else ''
    missing = [entry for entry in entries if entry not in current]
    if missing:
        with path.open('a', encoding='utf-8') as handle:
            if current and not current.endswith('\n'):
                handle.write('\n')
            handle.write('\n# AstraHeal local authentication state (sensitive; never commit)\n')
            for entry in missing:
                handle.write(entry + '\n')


def load_profile(framework: str | Path) -> dict[str, Any]:
    root = _root(framework)
    path = profile_path(root)
    if not path.exists():
        return {
            'schema_version': 'astraheal.runtime-profile/v1',
            'framework': str(root),
            'base_url': '',
            'routes': {},
            'auth': {'profile': 'default', 'storage_state': '', 'username': '', 'password_stored': False},
            'browser': {'strategy': 'standard', 'channel': '', 'cdp_endpoint': '', 'user_data_dir': ''},
        }
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('runtime profile must be a JSON object')
        data.setdefault('framework', str(root))
        data.setdefault('routes', {})
        data.setdefault('auth', {})
        data.setdefault('browser', {'strategy': 'standard', 'channel': '', 'cdp_endpoint': '', 'user_data_dir': ''})
        return data
    except Exception as exc:
        return {'ok': False, 'framework': str(root), 'error': f'{type(exc).__name__}: {exc}'}


def _keyring_set(framework: str | Path, username: str, password: str, profile_name: str = 'default') -> dict[str, Any]:
    if not password:
        return {'ok': True, 'stored': False, 'reason': 'password_not_supplied'}
    try:
        import keyring
        service = _service(framework, profile_name)
        keyring.set_password(service, username or profile_name, password)
        return {'ok': True, 'stored': True, 'service': service}
    except Exception as exc:
        return {
            'ok': False,
            'stored': False,
            'reason': 'secure_keyring_unavailable',
            'error': f'{type(exc).__name__}: {exc}',
            'message': 'Raw password was NOT written to disk. Use Playwright auth capture or environment variables on this machine.',
        }


def _keyring_get(framework: str | Path, username: str, profile_name: str = 'default') -> str:
    if not username:
        return ''
    try:
        import keyring
        return str(keyring.get_password(_service(framework, profile_name), username) or '')
    except Exception:
        return ''


def capture_auth_state(framework: str | Path, base_url: str, profile_name: str = 'default', browser_strategy: str = 'standard') -> dict[str, Any]:
    root = _root(framework)
    if not base_url:
        return {'ok': False, 'message': 'A base URL is required before authenticated-state capture.'}
    auth = auth_dir(root)
    auth.mkdir(parents=True, exist_ok=True)
    _ensure_gitignore(root)
    state = auth / f'{profile_name}.storage-state.json'
    local = root / 'node_modules' / '.bin' / ('playwright.cmd' if os.name == 'nt' else 'playwright')
    if local.exists():
        cmd = [str(local), 'codegen', f'--save-storage={state}']
    else:
        cmd = ['npx', '--no-install', 'playwright', 'codegen', f'--save-storage={state}']
    strategy = str(browser_strategy or 'standard').lower()
    if strategy in {'chrome', 'cdp'}:
        profile_dir = root / '.astraheal' / 'browser-profile'
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd.extend(['--channel=chrome', f'--user-data-dir={profile_dir}'])
    cmd.append(base_url)
    result = run(cmd, cwd=root, timeout=3600)
    return {
        'ok': bool(result.get('ok')) and state.exists(),
        'storage_state': str(state) if state.exists() else '',
        'command': cmd,
        'returncode': result.get('returncode'),
        'stdout': (result.get('stdout') or '')[-4000:],
        'stderr': (result.get('stderr') or '')[-4000:],
        'message': (
            'Authenticated browser state was saved locally and git-ignored. Raw credentials were not written to generated source.'
            if state.exists() else
            'Authentication capture did not create a storage-state file. Complete login in the opened browser and close the codegen window to save state.'
        ),
    }


def configure_profile(
    framework: str | Path,
    *,
    base_url: str = '',
    routes: list[str] | None = None,
    username: str = '',
    store_password: bool = False,
    password: str = '',
    capture_auth: bool = False,
    profile_name: str = 'default',
    browser_strategy: str = '',
    cdp_endpoint: str = '',
) -> dict[str, Any]:
    root = _root(framework)
    if not root.exists():
        return {'ok': False, 'message': f'Framework path does not exist: {root}'}
    current = load_profile(root)
    if current.get('ok') is False:
        return current
    effective_base = str(base_url or current.get('base_url') or '').strip()
    existing_routes = dict(current.get('routes') or {})
    existing_routes.update(parse_routes(routes, effective_base))
    auth = dict(current.get('auth') or {})
    browser = dict(current.get('browser') or {})
    strategy = str(browser_strategy or browser.get('strategy') or 'standard').lower()
    if strategy not in {'standard', 'chrome', 'cdp'}:
        return {'ok': False, 'message': f'Unsupported browser strategy: {strategy}. Use standard, chrome, or cdp.'}
    endpoint = str(cdp_endpoint or browser.get('cdp_endpoint') or '').strip()
    if strategy == 'cdp' and not endpoint:
        endpoint = 'http://127.0.0.1:9222'
    auth['profile'] = profile_name
    if username:
        auth['username'] = username
    secure_store = {'ok': True, 'stored': False}
    if store_password and not str(auth.get('username') or '').strip():
        return {'ok': False, 'message': '--store-password requires --username (or an existing configured username). Raw password was not requested or stored.'}
    if store_password:
        supplied = password or getpass.getpass('Application password (stored only in OS keyring): ')
        secure_store = _keyring_set(root, str(auth.get('username') or ''), supplied, profile_name)
        auth['password_stored'] = bool(secure_store.get('stored'))
    state_result: dict[str, Any] = {'ok': True, 'skipped': True}
    if capture_auth:
        state_result = (capture_auth_state(root, effective_base, profile_name) if strategy == 'standard' else capture_auth_state(root, effective_base, profile_name, strategy))
        if state_result.get('storage_state'):
            auth['storage_state'] = str(state_result['storage_state'])
    profile = {
        'schema_version': 'astraheal.runtime-profile/v1',
        'framework': str(root),
        'base_url': effective_base,
        'routes': existing_routes,
        'auth': {
            'profile': profile_name,
            'storage_state': str(auth.get('storage_state') or ''),
            'username': str(auth.get('username') or ''),
            'password_stored': bool(auth.get('password_stored')),
        },
        'browser': {
            'strategy': strategy,
            'channel': 'chrome' if strategy in {'chrome', 'cdp'} else '',
            'cdp_endpoint': endpoint if strategy == 'cdp' else '',
            'user_data_dir': str((root / '.astraheal' / 'browser-profile').resolve()) if strategy in {'chrome', 'cdp'} else '',
        },
        'security': {
            'raw_password_in_profile': False,
            'storage_state_sensitive': True,
            'storage_state_gitignored': True,
        },
    }
    path = profile_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    _ensure_gitignore(root)
    write_json(path, profile)
    ok = bool(secure_store.get('ok', True)) and bool(state_result.get('ok', True))
    return {
        'ok': ok,
        'profile': profile,
        'profile_file': str(path),
        'secure_password_store': secure_store,
        'auth_capture': state_result,
        'message': 'Framework runtime profile saved. The same profile is used by all Playwright/Cucumber framework flavors.',
    }


def runtime_context(framework: str | Path, *, base_url_override: str = '') -> dict[str, Any]:
    root = _root(framework)
    profile = load_profile(root)
    if profile.get('ok') is False:
        return profile
    auth = dict(profile.get('auth') or {})
    browser = dict(profile.get('browser') or {})
    base_url = str(base_url_override or profile.get('base_url') or os.getenv('BASE_URL') or '').strip()
    routes = {str(k): _normalise_url(base_url, str(v)) for k, v in dict(profile.get('routes') or {}).items()}
    username = str(auth.get('username') or os.getenv('ASTRAHEAL_APP_USERNAME') or '')
    password = os.getenv('ASTRAHEAL_APP_PASSWORD') or _keyring_get(root, username, str(auth.get('profile') or 'default'))
    storage_state = str(auth.get('storage_state') or os.getenv('ASTRAHEAL_STORAGE_STATE') or '')
    if storage_state and not Path(storage_state).exists():
        storage_state = ''
    execution_env: dict[str, str] = {}
    if base_url:
        execution_env['BASE_URL'] = base_url
        execution_env['TEST_BASE_URL'] = base_url
    if username:
        execution_env['ASTRAHEAL_APP_USERNAME'] = username
    if password:
        execution_env['ASTRAHEAL_APP_PASSWORD'] = password
    if storage_state:
        execution_env['ASTRAHEAL_STORAGE_STATE'] = storage_state
    browser_strategy = str(browser.get('strategy') or 'standard').lower()
    browser_channel = str(browser.get('channel') or '')
    cdp_endpoint = str(browser.get('cdp_endpoint') or '')
    execution_env['ASTRAHEAL_BROWSER_STRATEGY'] = browser_strategy
    if browser_channel:
        execution_env['ASTRAHEAL_PLAYWRIGHT_CHANNEL'] = browser_channel
    if cdp_endpoint:
        execution_env['ASTRAHEAL_CDP_ENDPOINT'] = cdp_endpoint
    for name, value in routes.items():
        if value:
            execution_env[_route_env_name(name)] = value
    # Codex receives route metadata and browser authentication state, but not raw password.
    codex_env = {k: v for k, v in execution_env.items() if k not in {'ASTRAHEAL_APP_USERNAME', 'ASTRAHEAL_APP_PASSWORD'}}
    # Browser strategy is persisted during configure. Standard mode preserves
    # the historical v1.4.8 headless Chromium path. Chrome mode uses branded
    # Google Chrome. CDP mode attaches MCP grounding to an already-running Chrome.
    if browser_strategy == 'cdp' and cdp_endpoint:
        codex_env['PLAYWRIGHT_MCP_CDP_ENDPOINT'] = cdp_endpoint
        codex_env.pop('PLAYWRIGHT_MCP_HEADLESS', None)
    elif browser_strategy == 'chrome':
        codex_env['PLAYWRIGHT_MCP_BROWSER'] = 'chrome'
        codex_env['PLAYWRIGHT_MCP_HEADLESS'] = 'false'
        if browser.get('user_data_dir'):
            codex_env['PLAYWRIGHT_MCP_USER_DATA_DIR'] = str(browser.get('user_data_dir'))
    else:
        codex_env['PLAYWRIGHT_MCP_HEADLESS'] = 'true'
    if storage_state and browser_strategy != 'cdp':
        codex_env['PLAYWRIGHT_MCP_STORAGE_STATE'] = storage_state
    return {
        'ok': True,
        'framework': str(root),
        'base_url': base_url,
        'routes': routes,
        'browser': {
            'strategy': browser_strategy, 'channel': browser_channel, 'cdp_endpoint': cdp_endpoint,
            'user_data_dir': str(browser.get('user_data_dir') or ''),
        },
        'auth': {
            'username_present': bool(username),
            'password_available': bool(password),
            'storage_state': storage_state,
        },
        'execution_env': execution_env,
        'codex_env': codex_env,
        'profile_file': str(profile_path(root)),
    }
