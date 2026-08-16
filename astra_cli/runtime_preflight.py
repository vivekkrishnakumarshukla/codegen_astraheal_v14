from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .common import run


def _package(root: Path) -> dict[str, Any]:
    try:
        data = json.loads((root / 'package.json').read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _deps(pkg: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key in ('dependencies', 'devDependencies', 'peerDependencies'):
        values = pkg.get(key) or {}
        if isinstance(values, dict):
            out.update({str(k): str(v) for k, v in values.items()})
    return out


def _module_present(root: Path, name: str) -> bool:
    if name.startswith('@') and '/' in name:
        scope, package = name.split('/', 1)
        return (root / 'node_modules' / scope / package / 'package.json').exists()
    return (root / 'node_modules' / name / 'package.json').exists()


def _installed_package_version(root: Path, name: str) -> str:
    try:
        if name.startswith('@') and '/' in name:
            scope, pkg = name.split('/', 1)
            path = root / 'node_modules' / scope / pkg / 'package.json'
        else:
            path = root / 'node_modules' / name / 'package.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        return str(data.get('version') or '')
    except Exception:
        return ''


def _runtime_signature(root: Path, runner_mode: str) -> dict[str, Any]:
    def digest(path: Path) -> str:
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except Exception:
            return ''
    return {
        'runner_mode': runner_mode,
        'package_json': digest(root / 'package.json'),
        'package_lock': digest(root / 'package-lock.json') if (root / 'package-lock.json').exists() else '',
        'root_test_version': _installed_package_version(root, '@playwright/test'),
        'root_playwright_version': _installed_package_version(root, 'playwright'),
        'root_cucumber_version': _installed_package_version(root, '@cucumber/cucumber') or _installed_package_version(root, 'cucumber'),
        'root_typescript_version': _installed_package_version(root, 'typescript'),
    }


def _runtime_marker(root: Path) -> Path:
    return root / '.astraheal' / 'runtime' / 'framework-runtime-ready.json'


def _cached_runtime_ok(root: Path, runner_mode: str) -> bool:
    marker = _runtime_marker(root)
    if not marker.exists():
        return False
    try:
        payload = json.loads(marker.read_text(encoding='utf-8'))
    except Exception:
        return False
    return payload.get('signature') == _runtime_signature(root, runner_mode) and bool(payload.get('identity_ok', True))


def _write_runtime_marker(root: Path, runner_mode: str, *, identity_ok: bool = True) -> None:
    marker = _runtime_marker(root)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({'signature': _runtime_signature(root, runner_mode), 'identity_ok': bool(identity_ok)}, indent=2) + '\n', encoding='utf-8')


def _collect_dep_versions(tree: dict[str, Any], package_names: set[str]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {name: set() for name in package_names}
    seen: set[int] = set()
    def walk(node: Any) -> None:
        if not isinstance(node, dict) or id(node) in seen:
            return
        seen.add(id(node))
        deps = node.get('dependencies') or {}
        if isinstance(deps, dict):
            for name, meta in deps.items():
                if name in found and isinstance(meta, dict):
                    ver = str(meta.get('version') or '')
                    if ver:
                        found[name].add(ver)
                walk(meta)
    walk(tree)
    return found


def check_playwright_runtime_identity(root: Path, *, timeout: int = 60) -> dict[str, Any]:
    """Ensure Playwright Test CLI and imported test() resolve to one runtime identity."""
    test_version = _installed_package_version(root, '@playwright/test')
    runtime_version = _installed_package_version(root, 'playwright')
    npm = 'npm.cmd' if os.name == 'nt' else 'npm'
    tree_cmd = [npm, 'ls', '@playwright/test', 'playwright', '--all', '--json']
    tree_result = run(tree_cmd, cwd=root, timeout=timeout)
    raw = (tree_result.get('stdout') or '').strip()
    versions: dict[str, set[str]] = {'@playwright/test': set(), 'playwright': set()}
    if raw:
        try:
            versions = _collect_dep_versions(json.loads(raw), set(versions))
        except Exception:
            pass
    if test_version:
        versions['@playwright/test'].add(test_version)
    if runtime_version:
        versions['playwright'].add(runtime_version)
    conflicts: list[str] = []
    if len(versions['@playwright/test']) > 1:
        conflicts.append('multiple_@playwright/test_versions')
    if len(versions['playwright']) > 1:
        conflicts.append('multiple_playwright_versions')
    if test_version and runtime_version and test_version != runtime_version:
        conflicts.append('root_test_and_runtime_version_mismatch')
    return {
        'ok': not conflicts,
        'stage': 'playwright_runtime_identity',
        'framework': str(root),
        'root_test_version': test_version,
        'root_playwright_version': runtime_version,
        'resolved_versions': {k: sorted(v) for k, v in versions.items()},
        'conflicts': conflicts,
        'command': tree_cmd,
        'message': 'Playwright Test runtime identity is consistent.' if not conflicts else (
            'Conflicting Playwright Test runtimes were detected. Remove node_modules and reinstall from the target framework root before generation.'
        ),
    }


def _install_command(root: Path) -> list[str]:
    npm = 'npm.cmd' if os.name == 'nt' else 'npm'
    lock = root / 'package-lock.json'
    return [npm, 'ci', '--no-audit', '--no-fund'] if lock.exists() else [npm, 'install', '--package-lock=false', '--no-audit', '--no-fund']


def check_framework_runtime(
    framework: str | Path,
    *,
    runner_mode: str = 'playwright_test',
    auto_bootstrap: bool = False,
    timeout: int = 600,
    refresh_cache: bool = False,
) -> dict[str, Any]:
    """Check target Node runtime before code generation mutates source files.

    The Codegen agent has its own Python environment, but Playwright/Cucumber validation
    executes inside the *target framework*.  Therefore its package.json/node_modules are
    an independent prerequisite.
    """
    root = Path(framework).expanduser().resolve()
    pkg = _package(root)
    if not pkg:
        return {
            'ok': False,
            'stage': 'node_runtime_preflight',
            'reason': 'package_json_missing',
            'framework': str(root),
            'message': 'Target framework has no readable package.json. No framework files were modified.',
        }

    deps = _deps(pkg)
    required: list[str] = []
    if runner_mode in {'playwright_test', 'hybrid'}:
        # Native Playwright Test specs import test/expect from @playwright/test. The
        # browser-only `playwright` package is not an equivalent test runner.
        required.append('@playwright/test')
    if runner_mode in {'cucumber_js', 'hybrid'}:
        if '@cucumber/cucumber' in deps:
            required.append('@cucumber/cucumber')
        elif 'cucumber' in deps:
            required.append('cucumber')
        else:
            required.append('@cucumber/cucumber')
        # This agent supports Playwright-backed Cucumber, not browserless Cucumber.
        if '@playwright/test' in deps:
            required.append('@playwright/test')
        elif 'playwright' in deps:
            required.append('playwright')
        else:
            required.append('@playwright/test')

    # TypeScript is required only for the stricter noEmit validation gate.  If it is
    # declared by the target framework, insist that it is actually installed.
    if 'typescript' in deps:
        required.append('typescript')

    missing_declared = [name for name in required if name not in deps]
    missing_installed = [name for name in required if name in deps and not _module_present(root, name)]

    if '@cucumber/cucumber' in required and '@cucumber/cucumber' not in deps and 'cucumber' in deps and not _module_present(root, 'cucumber'):
        missing_installed.append('cucumber')

    if not refresh_cache and not missing_declared and not missing_installed and _cached_runtime_ok(root, runner_mode):
        return {
            'ok': True, 'stage': 'node_runtime_preflight', 'framework': str(root), 'runner_mode': runner_mode,
            'bootstrapped': False, 'cached': True,
            'message': 'Target framework runtime was prepared during configuration; repeated npm dependency-tree checks were skipped.'
        }

    if missing_declared:
        return {
            'ok': False,
            'stage': 'node_runtime_preflight',
            'reason': 'runner_dependency_not_declared',
            'framework': str(root),
            'runner_mode': runner_mode,
            'missing_dependencies': sorted(set(missing_declared)),
            'message': (
                'The target framework does not declare the runner required for this generation mode. '
                'AstraHeal will not modify package.json automatically; request a framework proposal/approval first.'
            ),
        }

    if missing_installed and auto_bootstrap:
        command = _install_command(root)
        result = run(command, cwd=root, timeout=timeout)
        still_missing = [name for name in sorted(set(missing_installed)) if not _module_present(root, name)]
        if result.get('ok') and not still_missing:
            if runner_mode in {'playwright_test', 'hybrid'}:
                identity = check_playwright_runtime_identity(root)
                if not identity.get('ok'):
                    return {
                        'ok': False,
                        'stage': 'node_runtime_preflight',
                        'reason': 'playwright_runtime_conflict',
                        'framework': str(root),
                        'runner_mode': runner_mode,
                        'bootstrapped': True,
                        'command': command,
                        'playwright_runtime_identity': identity,
                        'message': identity.get('message'),
                    }
            _write_runtime_marker(root, runner_mode, identity_ok=True)
            return {
                'ok': True,
                'stage': 'node_runtime_preflight',
                'framework': str(root),
                'runner_mode': runner_mode,
                'bootstrapped': True,
                'cached': False,
                'command': command,
                'message': 'Target framework Node dependencies were installed before generation.',
            }
        return {
            'ok': False,
            'stage': 'node_runtime_preflight',
            'reason': 'dependency_bootstrap_failed',
            'framework': str(root),
            'runner_mode': runner_mode,
            'missing_dependencies': still_missing or sorted(set(missing_installed)),
            'command': command,
            'stdout': (result.get('stdout') or '')[-6000:],
            'stderr': (result.get('stderr') or '')[-6000:],
            'message': 'npm dependency bootstrap failed before generation. No framework source files were modified.',
        }

    if missing_installed:
        command = _install_command(root)
        return {
            'ok': False,
            'stage': 'node_runtime_preflight',
            'reason': 'dependencies_not_installed',
            'framework': str(root),
            'runner_mode': runner_mode,
            'missing_dependencies': sorted(set(missing_installed)),
            'recommended_command': ' '.join(command),
            'message': (
                'Target framework dependencies are declared but not installed. Run the recommended npm command '
                'or pass --bootstrap-framework-deps. No generated/source files were touched.'
            ),
        }

    if runner_mode in {'playwright_test', 'hybrid'}:
        identity = check_playwright_runtime_identity(root)
        if not identity.get('ok'):
            return {
                'ok': False,
                'stage': 'node_runtime_preflight',
                'reason': 'playwright_runtime_conflict',
                'framework': str(root),
                'runner_mode': runner_mode,
                'playwright_runtime_identity': identity,
                'message': identity.get('message'),
            }

    _write_runtime_marker(root, runner_mode, identity_ok=True)
    return {
        'ok': True,
        'stage': 'node_runtime_preflight',
        'framework': str(root),
        'runner_mode': runner_mode,
        'bootstrapped': False,
        'cached': False,
        'message': 'Target framework Node runtime is ready for generation and validation.',
    }


def install_framework_browsers(framework: str | Path, *, browsers: list[str] | None = None, timeout: int = 1200, force: bool = False) -> dict[str, Any]:
    """Prepare target Node Playwright browser revisions once, then reuse them."""
    root = Path(framework).expanduser().resolve()
    requested = sorted(set(browsers or ['chromium']))
    version = _installed_package_version(root, '@playwright/test') or _installed_package_version(root, 'playwright') or 'unknown'
    marker = root / '.astraheal' / 'runtime' / 'playwright-browsers.json'
    if not force and marker.exists():
        try:
            cached = json.loads(marker.read_text(encoding='utf-8'))
            if str(cached.get('playwright_version') or '') == version and set(requested).issubset(set(cached.get('browsers') or [])):
                return {'ok': True, 'stage': 'browser_runtime_setup', 'framework': str(root), 'cached': True,
                        'playwright_version': version, 'browsers': requested,
                        'message': 'Target Playwright browser runtime already prepared; install step skipped.'}
        except Exception:
            pass
    local = root / 'node_modules' / '.bin' / ('playwright.cmd' if os.name == 'nt' else 'playwright')
    if local.exists():
        cmd = [str(local), 'install', *requested]
    elif (root / 'node_modules' / '@playwright' / 'test').exists() or (root / 'node_modules' / 'playwright').exists():
        npx = 'npx.cmd' if os.name == 'nt' else 'npx'
        cmd = [npx, '--no-install', 'playwright', 'install', *requested]
    else:
        return {'ok': False, 'stage': 'browser_runtime_setup', 'reason': 'playwright_node_package_missing', 'framework': str(root),
                'message': 'Target framework Playwright package is not installed; browser engines cannot be prepared.'}
    result = run(cmd, cwd=root, timeout=timeout)
    ok = bool(result.get('ok'))
    if ok:
        marker.parent.mkdir(parents=True, exist_ok=True)
        existing = []
        if marker.exists():
            try: existing = list(json.loads(marker.read_text(encoding='utf-8')).get('browsers') or [])
            except Exception: existing = []
        marker.write_text(json.dumps({'playwright_version': version, 'browsers': sorted(set(existing) | set(requested))}, indent=2) + '\n', encoding='utf-8')
    return {'ok': ok, 'stage': 'browser_runtime_setup', 'framework': str(root), 'cached': False,
            'playwright_version': version, 'browsers': requested, 'command': cmd, 'returncode': result.get('returncode'),
            'stdout': (result.get('stdout') or '')[-3000:], 'stderr': (result.get('stderr') or '')[-3000:],
            'message': 'Target framework Playwright browser runtime prepared and cached.' if ok else 'Target framework Playwright browser installation failed.'}

