from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from difflib import SequenceMatcher
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .common import ARTIFACTS, codex_exec, run, run_streaming, write_json
from .progress import progress
from .framework_architecture import architecture_prompt, validate_changed_paths
from .failure_diagnostics import classify_execution_failure
from .execution_outcome import parse_playwright_report

_IGNORED = {'node_modules', '.git', 'playwright-report', 'test-results', 'reports', 'coverage', '.qa-cache', '.aiqa-history', '.astraheal', 'dist', 'build'}
_FOUNDATION_NAMES = {
    'package.json', 'package-lock.json', 'npm-shrinkwrap.json', 'playwright.config.ts', 'playwright.config.js', 'playwright.config.mts', 'playwright.config.mjs', 'playwright.config.cjs',
    'tsconfig.json', 'cucumber.json', 'cucumber.yaml', 'cucumber.yml', 'cucumber.js', 'cucumber.mjs', 'cucumber.cjs', 'cucumber.config.js', 'cucumber.config.mjs', 'cucumber.config.cjs', 'cucumber.config.ts', '.cucumberrc', '.cucumberrc.json',
}


def _rel(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _tracked_files_with_meta(root: Path) -> tuple[dict[str, str], dict[str, tuple[int, int]]]:
    result: dict[str, str] = {}
    meta: dict[str, tuple[int, int]] = {}
    for p in root.rglob('*'):
        if not p.is_file():
            continue
        rel = _rel(p, root)
        if any(part in _IGNORED for part in Path(rel).parts):
            continue
        try:
            st = p.stat()
            meta[rel] = (int(st.st_size), int(st.st_mtime_ns))
            result[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
        except Exception:
            continue
    return result, meta


def _tracked_files(root: Path) -> dict[str, str]:
    return _tracked_files_with_meta(root)[0]


def _after_state_metadata(root: Path, before: dict[str, str], before_meta: dict[str, tuple[int, int]]) -> tuple[dict[str, str], list[str]]:
    current_meta: dict[str, tuple[int, int]] = {}
    for p in root.rglob('*'):
        if not p.is_file():
            continue
        rel = _rel(p, root)
        if any(part in _IGNORED for part in Path(rel).parts):
            continue
        try:
            st = p.stat()
            current_meta[rel] = (int(st.st_size), int(st.st_mtime_ns))
        except Exception:
            continue
    candidates = {rel for rel in set(before_meta) | set(current_meta) if before_meta.get(rel) != current_meta.get(rel)}
    after = dict(before)
    for rel in candidates:
        digest = _hash_file(root / rel)
        if digest is None:
            after.pop(rel, None)
        else:
            after[rel] = digest
    changed = sorted(rel for rel in candidates if before.get(rel) != after.get(rel))
    return after, changed


def _git_tracked_paths(root: Path) -> set[str] | None:
    """Return tracked paths without reading file contents.

    Used only for a clean Git working tree so rollback can restore changed tracked
    files directly from HEAD. Dirty repositories deliberately fall back to the
    conservative byte-for-byte backup path to protect user work.
    """
    if not (root / '.git').exists():
        return None
    result = run(['git', 'ls-files', '-z'], cwd=root, timeout=30)
    if not result.get('ok'):
        return None
    paths: set[str] = set()
    for raw in (result.get('stdout') or '').split('\0'):
        rel = raw.strip().replace('\\', '/')
        if rel and not any(part in _IGNORED for part in Path(rel).parts):
            paths.add(rel)
    return paths


def _git_status_paths(root: Path) -> set[str] | None:
    if not (root / '.git').exists():
        return None
    commands = [
        ['git', 'diff', '--name-only', '-z'],
        ['git', 'diff', '--cached', '--name-only', '-z'],
        ['git', 'ls-files', '--others', '--exclude-standard', '-z'],
    ]
    paths: set[str] = set()
    for cmd in commands:
        result = run(cmd, cwd=root, timeout=30)
        if not result.get('ok'):
            return None
        for raw in (result.get('stdout') or '').split('\0'):
            rel = raw.strip().replace('\\', '/')
            if rel and not any(part in _IGNORED for part in Path(rel).parts):
                paths.add(rel)
    return paths


def _hash_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except Exception:
        return None


def _after_state_fast(root: Path, before: dict[str, str], before_git_paths: set[str] | None, before_meta: dict[str, tuple[int, int]] | None = None) -> tuple[dict[str, str], list[str]]:
    """Detect Codex changes without re-hashing the entire repository when Git is available."""
    after_git_paths = _git_status_paths(root) if before_git_paths is not None else None
    if after_git_paths is None:
        if before_meta is not None:
            return _after_state_metadata(root, before, before_meta)
        after = _tracked_files(root)
        changed = sorted(rel for rel in set(before) | set(after) if before.get(rel) != after.get(rel))
        return after, changed
    candidates = set(before_git_paths or set()) | set(after_git_paths)
    after = dict(before)
    for rel in candidates:
        path = root / rel
        digest = _hash_file(path)
        if digest is None:
            after.pop(rel, None)
        else:
            after[rel] = digest
    changed = sorted(rel for rel in candidates if before.get(rel) != after.get(rel))
    return after, changed


def _expected_spec_path(plan: dict[str, Any]) -> str:
    naming = plan.get('generation_naming') or {}
    return str(naming.get('expected_spec_path') or '').replace('\\', '/').strip('/')


def _enforce_user_spec_name(root: Path, before: dict[str, str], after: dict[str, str], changed: list[str], plan: dict[str, Any]) -> dict[str, Any]:
    """Normalize a single wrongly named generated spec to the user-requested spec path.

    Multiple generated specs are not merged automatically because merging executable
    tests can change semantics; they are rejected by the naming validation instead.
    """
    expected = _expected_spec_path(plan)
    if not expected or str(plan.get('requested_output_mode') or 'playwright') not in {'playwright', 'both'}:
        return {'ok': True, 'expected_spec_path': expected, 'renamed_from': '', 'changed_files': changed, 'after': after}
    expected_path = root / expected
    spec_changes = [rel for rel in changed if rel.endswith(('.spec.ts', '.test.ts', '.spec.tsx', '.test.tsx'))]
    if expected in spec_changes or expected_path.exists():
        return {'ok': True, 'expected_spec_path': expected, 'renamed_from': '', 'changed_files': changed, 'after': after}
    if len(spec_changes) == 1:
        actual = spec_changes[0]
        src = root / actual
        if src.exists() and not expected_path.exists():
            expected_path.parent.mkdir(parents=True, exist_ok=True)
            src.replace(expected_path)
            new_after = dict(after)
            new_after.pop(actual, None)
            digest = _hash_file(expected_path)
            if digest:
                new_after[expected] = digest
            new_changed = [x for x in changed if x != actual]
            new_changed.append(expected)
            return {'ok': True, 'expected_spec_path': expected, 'renamed_from': actual, 'changed_files': sorted(set(new_changed)), 'after': new_after}
    return {'ok': False, 'expected_spec_path': expected, 'renamed_from': '', 'changed_files': changed, 'after': after,
            'reason': 'user_named_spec_not_generated', 'actual_generated_specs': spec_changes}


def _validate_user_naming(root: Path, before: dict[str, str], changed: list[str], plan: dict[str, Any]) -> dict[str, Any]:
    naming = plan.get('generation_naming') or {}
    expected = str(naming.get('expected_spec_path') or '').replace('\\', '/').strip('/')
    if not expected or str(plan.get('requested_output_mode') or 'playwright') not in {'playwright', 'both'}:
        return {'ok': True, 'expected_spec_path': expected, 'issues': []}
    specs = [rel for rel in changed if rel.endswith(('.spec.ts', '.test.ts', '.spec.tsx', '.test.tsx'))]
    issues: list[dict[str, Any]] = []
    if expected not in specs and not (root / expected).exists():
        issues.append({'rule': 'user_named_spec_missing', 'expected': expected, 'actual': specs})
    extra_created = [rel for rel in specs if rel != expected and rel not in before]
    if extra_created:
        issues.append({'rule': 'scenario_id_spec_files_forbidden_by_user_naming_contract', 'expected': expected, 'extra_created_specs': extra_created})

    family = str(plan.get('framework_family') or '')
    # For generic/non-enterprise POM flavors, any NEW support file must be derived
    # from the user-named spec. Existing framework pages/locators are intentionally
    # exempt because reuse-before-create is the higher-priority contract.
    if family in {'simple_playwright', 'pom_playwright', 'layered_pom_playwright'}:
        contract = plan.get('framework_contract') or {}
        spec_key = re.sub(r'[^a-z0-9]+', '', str(naming.get('spec_stem') or '').lower())
        page_roots = [str(x).replace('\\','/').strip('/') for x in (contract.get('page_roots') or [])]
        locator_roots = [str(x).replace('\\','/').strip('/') for x in (contract.get('locator_roots') or [])]
        for rel in [x for x in changed if x not in before and x.endswith(('.ts','.tsx'))]:
            low = rel.replace('\\','/').lower()
            file_key = re.sub(r'[^a-z0-9]+', '', Path(rel).stem.lower())
            in_page = any(low.startswith(r.lower().rstrip('/') + '/') for r in page_roots if r)
            in_locator = any(low.startswith(r.lower().rstrip('/') + '/') for r in locator_roots if r)
            if in_page and spec_key and spec_key not in file_key:
                issues.append({'rule': 'new_page_file_must_derive_from_user_spec_name', 'file': rel, 'spec_stem': naming.get('spec_stem')})
            if in_locator and spec_key and spec_key not in file_key:
                issues.append({'rule': 'new_locator_file_must_derive_from_user_spec_name', 'file': rel, 'spec_stem': naming.get('spec_stem')})
    return {'ok': not issues, 'expected_spec_path': expected, 'issues': issues}


def _copy_baseline(root: Path, rels: list[str], backup: Path) -> None:
    for rel in rels:
        src = root / rel
        if not src.exists() or not src.is_file():
            continue
        dst = backup / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _restore(root: Path, before: dict[str, str], after: dict[str, str], backup: Path) -> dict[str, Any]:
    restored, deleted = [], []
    changed = sorted(set(before) | set(after))
    for rel in changed:
        old_hash, new_hash = before.get(rel), after.get(rel)
        if old_hash == new_hash:
            continue
        target = root / rel
        baseline = backup / rel
        if old_hash is None:
            if target.exists():
                target.unlink()
                deleted.append(rel)
        elif baseline.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(baseline, target)
            restored.append(rel)
    return {'restored': restored, 'deleted_new_files': deleted}


def _restore_git_clean(root: Path, before: dict[str, str], after: dict[str, str]) -> dict[str, Any]:
    """Rollback a repository that was clean before Codex without a full backup.

    Clean tracked files are restored from Git HEAD; files created by Codex are
    deleted. This is intentionally used only when the pre-generation working tree
    was clean, so it can never overwrite pre-existing user edits.
    """
    restored: list[str] = []
    deleted: list[str] = []
    errors: list[dict[str, str]] = []
    for rel in sorted(set(before) | set(after)):
        if before.get(rel) == after.get(rel):
            continue
        target = root / rel
        if rel not in before:
            try:
                if target.is_file() or target.is_symlink():
                    target.unlink()
                    deleted.append(rel)
            except Exception as exc:
                errors.append({'file': rel, 'error': f'{type(exc).__name__}: {exc}'})
            continue
        try:
            proc = subprocess.run(
                ['git', 'show', f'HEAD:{rel}'], cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=30, check=False,
            )
            if proc.returncode != 0:
                errors.append({'file': rel, 'error': proc.stderr.decode('utf-8', 'replace')[:1000]})
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(proc.stdout)
            restored.append(rel)
        except Exception as exc:
            errors.append({'file': rel, 'error': f'{type(exc).__name__}: {exc}'})
    return {'restored': restored, 'deleted_new_files': deleted, 'errors': errors, 'mode': 'git_head_fast'}


def _restore_git_incremental(
    root: Path, before: dict[str, str], after: dict[str, str], backup: Path,
    pre_dirty: set[str], tracked_before: set[str],
) -> dict[str, Any]:
    """Restore Git repo while preserving all pre-generation dirty/untracked work.

    Pre-existing dirty files are restored from the small targeted backup. Files
    that were clean/tracked before Codex are restored from HEAD. New Codex files
    are deleted. This avoids a full repository backup even when the working tree
    already contains user changes.
    """
    restored: list[str] = []
    deleted: list[str] = []
    errors: list[dict[str, str]] = []
    for rel in sorted(set(before) | set(after) | set(pre_dirty)):
        if before.get(rel) == after.get(rel):
            continue
        target = root / rel
        if rel in pre_dirty:
            baseline = backup / rel
            if rel in before and baseline.exists():
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(baseline, target)
                    restored.append(rel)
                except Exception as exc:
                    errors.append({'file': rel, 'error': f'{type(exc).__name__}: {exc}'})
            elif rel not in before:
                try:
                    if target.is_file() or target.is_symlink():
                        target.unlink(); deleted.append(rel)
                except Exception as exc:
                    errors.append({'file': rel, 'error': f'{type(exc).__name__}: {exc}'})
            continue
        if rel in tracked_before:
            try:
                proc = subprocess.run(
                    ['git', 'show', f'HEAD:{rel}'], cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=30, check=False,
                )
                if proc.returncode != 0:
                    errors.append({'file': rel, 'error': proc.stderr.decode('utf-8', 'replace')[:1000]})
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(proc.stdout); restored.append(rel)
            except Exception as exc:
                errors.append({'file': rel, 'error': f'{type(exc).__name__}: {exc}'})
        else:
            try:
                if target.is_file() or target.is_symlink():
                    target.unlink(); deleted.append(rel)
            except Exception as exc:
                errors.append({'file': rel, 'error': f'{type(exc).__name__}: {exc}'})
    return {'restored': restored, 'deleted_new_files': deleted, 'errors': errors, 'mode': 'git_incremental_fast'}


def _restore_selected_to_baseline(
    root: Path, rels: list[str], before: dict[str, str], backup: Path,
    snapshot_mode: str, pre_dirty: set[str],
) -> dict[str, Any]:
    """Restore only forbidden foundation paths; testcase-scoped files are untouched."""
    restored: list[str] = []
    deleted: list[str] = []
    errors: list[dict[str, str]] = []
    for rel in sorted(set(rels)):
        target = root / rel
        old_exists = rel in before
        try:
            if not old_exists:
                if target.is_file() or target.is_symlink():
                    target.unlink(); deleted.append(rel)
                continue
            baseline = backup / rel
            if snapshot_mode == 'conservative_backup' or rel in pre_dirty:
                if not baseline.exists():
                    errors.append({'file': rel, 'error': 'Baseline backup is missing.'}); continue
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(baseline, target); restored.append(rel)
            else:
                proc = subprocess.run(['git','show',f'HEAD:{rel}'], cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False)
                if proc.returncode != 0:
                    errors.append({'file': rel, 'error': proc.stderr.decode('utf-8','replace')[:1000]}); continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(proc.stdout); restored.append(rel)
        except Exception as exc:
            errors.append({'file': rel, 'error': f'{type(exc).__name__}: {exc}'})
    return {'restored': restored, 'deleted_new_files': deleted, 'errors': errors}


def _foundation_change(rel: str) -> bool:
    p = Path(rel)
    if p.name in _FOUNDATION_NAMES:
        return True
    low = rel.lower().replace('\\', '/')
    return low.endswith('/base.page.ts') or low.endswith('/basepage.ts') or low.endswith('/base.fixture.ts') or low.endswith('/test-fixture.ts') or '/reporters/' in low or '/world/' in low or '/hooks/' in low


_TEST_IMPORT_RE = re.compile(r"import\s*\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]", re.S)


def _test_import_sources(text: str) -> list[str]:
    sources: list[str] = []
    for names, source in _TEST_IMPORT_RE.findall(text):
        # Executable test binding: `test`, `test as x`; ignore type-only imports.
        if re.search(r'(^|,)\s*test(?:\s+as\s+\w+)?\s*(,|$)', names):
            sources.append(source.strip())
    return sources


def _canonical_test_import(plan: dict[str, Any]) -> str:
    source = str(plan.get('fixture_import') or '').strip()
    return source or '@playwright/test'


def _normalize_playwright_test_identity(root: Path, specs: list[str], plan: dict[str, Any]) -> dict[str, Any]:
    """Repair only unambiguous generated-spec test import source mismatches."""
    expected = _canonical_test_import(plan)
    changed: list[str] = []
    for rel in specs:
        path = root / rel
        try:
            text = path.read_text(encoding='utf-8', errors='ignore')
        except Exception:
            continue
        sources = _test_import_sources(text)
        unique = sorted(set(sources))
        if len(unique) != 1 or unique[0] == expected:
            continue
        actual = unique[0]
        # Safe deterministic repair: only the import declaration that owns executable `test`.
        def repl(match: re.Match[str]) -> str:
            names, source = match.group(1), match.group(2)
            if source == actual and re.search(r'(^|,)\s*test(?:\s+as\s+\w+)?\s*(,|$)', names):
                return match.group(0).replace(f"'{source}'", f"'{expected}'").replace(f'"{source}"', f'"{expected}"')
            return match.group(0)
        updated = _TEST_IMPORT_RE.sub(repl, text)
        if updated != text:
            path.write_text(updated, encoding='utf-8')
            changed.append(rel)
    return {'ok': True, 'canonical_test_import': expected, 'normalized_specs': changed}


def _validate_playwright_test_identity(root: Path, specs: list[str], plan: dict[str, Any]) -> dict[str, Any]:
    expected = _canonical_test_import(plan)
    issues: list[dict[str, str]] = []
    for rel in specs:
        path = root / rel
        try:
            text = path.read_text(encoding='utf-8', errors='ignore')
        except Exception:
            issues.append({'file': rel, 'rule': 'spec_unreadable'})
            continue
        sources = _test_import_sources(text)
        if not sources:
            issues.append({'file': rel, 'rule': 'missing_executable_test_import', 'expected': expected})
            continue
        unique = sorted(set(sources))
        if len(unique) != 1:
            issues.append({'file': rel, 'rule': 'multiple_test_runtime_imports', 'sources': ', '.join(unique), 'expected': expected})
        elif unique[0] != expected:
            issues.append({'file': rel, 'rule': 'wrong_test_runtime_import', 'actual': unique[0], 'expected': expected})
        if any(src in {'playwright/test', 'playwright'} for src in unique):
            issues.append({'file': rel, 'rule': 'browser_package_used_as_test_runtime', 'sources': ', '.join(unique), 'expected': expected})
    return {'ok': not issues, 'canonical_test_import': expected, 'checked_specs': specs, 'issues': issues}



def _ensure_execution_browser_channel(root: Path, changed: list[str], plan: dict[str, Any]) -> dict[str, Any]:
    """Apply configured branded-Chrome execution only to newly generated specs.

    This avoids modifying playwright.config.* and preserves every v1.4.8 framework
    foundation contract. Standard mode is a no-op.
    """
    browser = dict((plan.get('runtime') or {}).get('browser') or {})
    strategy = str(browser.get('strategy') or 'standard').lower()
    channel = str(browser.get('channel') or '')
    if strategy not in {'chrome', 'cdp'} or channel != 'chrome':
        return {'ok': True, 'applied': False, 'strategy': strategy}
    updated: list[str] = []
    for rel in changed:
        if not rel.endswith(('.spec.ts', '.test.ts', '.spec.tsx', '.test.tsx')):
            continue
        path = root / rel
        if not path.exists():
            continue
        text = path.read_text(encoding='utf-8', errors='replace')
        if re.search(r"\btest\.use\s*\(\s*\{[^}]*\bchannel\s*:", text, re.S):
            continue
        lines = text.splitlines()
        last_import = -1
        for idx, line in enumerate(lines):
            if line.lstrip().startswith('import '):
                last_import = idx
        if last_import < 0 or not re.search(r"\btest\b", text):
            continue
        lines.insert(last_import + 1, "")
        lines.insert(last_import + 2, "test.use({ channel: 'chrome' });")
        path.write_text('\n'.join(lines).rstrip() + '\n', encoding='utf-8')
        updated.append(rel)
    return {'ok': True, 'applied': bool(updated), 'strategy': strategy, 'channel': channel, 'updated_specs': updated}


def _playwright_list(root: Path, specs: list[str], module: str) -> dict[str, Any]:
    if not specs:
        return {'ok': False, 'skipped': False, 'reason': 'Codex did not create or modify a .spec.ts file.'}
    local = root / 'node_modules' / '.bin' / ('playwright.cmd' if os.name == 'nt' else 'playwright')
    if local.exists():
        cmd = [str(local), 'test', *specs, '--list']
    elif not (root / 'node_modules' / '@playwright' / 'test').exists():
        return {'ok': None, 'skipped': True, 'reason': 'Target framework dependencies are not installed; architecture checks passed but Playwright --list could not be executed.'}
    else:
        cmd = ['npx', '--no-install', 'playwright', 'test', *specs, '--list']
    if module:
        cmd.append(f'--project={module}')
    env = os.environ.copy()
    env['ASTRAHEAL_PLAYWRIGHT_DISCOVERY_ONLY'] = '1'
    result = run(cmd, cwd=root, timeout=180, extra_env=env)
    combined = ((result.get('stdout') or '') + '\n' + (result.get('stderr') or '')).strip()
    return {
        'ok': bool(result.get('ok')) and not bool(re.search(r'\bNo tests found\b', combined, re.I)),
        'command': cmd,
        'returncode': result.get('returncode'),
        'stdout': (result.get('stdout') or '')[-12000:],
        'stderr': (result.get('stderr') or '')[-12000:],
        'no_tests_found': bool(re.search(r'\bNo tests found\b', combined, re.I)),
    }



def _cucumber_dry_run(root: Path, features: list[str]) -> dict[str, Any]:
    if not features:
        return {'ok': False, 'skipped': False, 'reason': 'Codex did not create or modify a .feature file for Cucumber output.'}
    local_names = [
        root / 'node_modules' / '.bin' / ('cucumber-js.cmd' if os.name == 'nt' else 'cucumber-js'),
        root / 'node_modules' / '.bin' / ('cucumber.cmd' if os.name == 'nt' else 'cucumber'),
    ]
    local = next((x for x in local_names if x.exists()), None)
    if local:
        cmd = [str(local), *features, '--dry-run']
    elif not (root / 'node_modules' / '@cucumber' / 'cucumber').exists() and not (root / 'node_modules' / 'cucumber').exists():
        return {'ok': None, 'skipped': True, 'reason': 'Target Cucumber dependencies are not installed.'}
    else:
        cmd = ['npx', '--no-install', 'cucumber-js', *features, '--dry-run']
    result = run(cmd, cwd=root, timeout=180)
    combined = ((result.get('stdout') or '') + '\n' + (result.get('stderr') or '')).strip()
    return {
        'ok': bool(result.get('ok')) and not bool(re.search(r'undefined|ambiguous|failed', combined, re.I)),
        'command': cmd,
        'returncode': result.get('returncode'),
        'stdout': (result.get('stdout') or '')[-12000:],
        'stderr': (result.get('stderr') or '')[-12000:],
    }


def _runner_validation(root: Path, changed: list[str], plan: dict[str, Any], *, fast_live_execution: bool = False) -> dict[str, Any]:
    runner = str(plan.get('runner_mode') or (plan.get('framework_contract') or {}).get('runner_mode') or 'playwright_test')
    requested = str(plan.get('requested_output_mode') or 'playwright')
    specs = [rel for rel in changed if rel.endswith(('.spec.ts', '.test.ts', '.spec.tsx', '.test.tsx'))]
    features = [rel for rel in changed if rel.endswith('.feature')]
    module = str(plan.get('module') or '')

    checks: dict[str, Any] = {}
    need_playwright = requested in {'playwright', 'both'} or (runner in {'playwright_test', 'hybrid'} and bool(specs))
    need_cucumber = requested in {'cucumber', 'both'} or (runner in {'cucumber_js', 'hybrid'} and bool(features))

    if need_playwright:
        checks['playwright_test_identity_normalization'] = _normalize_playwright_test_identity(root, specs, plan)
        checks['playwright_test_identity'] = _validate_playwright_test_identity(root, specs, plan)
        if checks['playwright_test_identity'].get('ok'):
            if fast_live_execution:
                checks['playwright_list'] = {'ok': True, 'skipped': True, 'reason': 'Deferred to immediate exact generated-test execution.'}
            else:
                checks['playwright_list'] = _playwright_list(root, specs, module if str(plan.get('framework_family')) == 'racpad_enterprise_playwright' else '')
        else:
            checks['playwright_list'] = {'ok': False, 'skipped': True, 'reason': 'Generated spec uses a different Playwright test runtime import than the target framework.'}
    if need_cucumber:
        checks['cucumber_dry_run'] = ({'ok': True, 'skipped': True, 'reason': 'Deferred to immediate exact generated-feature execution.'} if fast_live_execution else _cucumber_dry_run(root, features))

    if not checks:
        return {'ok': False, 'checks': {}, 'reason': 'No runner-specific generated artifact was detected.'}
    failures = [name for name, value in checks.items() if value.get('ok') is False]
    skipped = [name for name, value in checks.items() if value.get('ok') is None]
    return {
        'ok': not failures,
        'checks': checks,
        'failed_checks': failures,
        'skipped_checks': skipped,
        'runner_mode': runner,
        'requested_output_mode': requested,
    }



def _normalized_intent_text(normalized_testcases: dict[str, Any]) -> str:
    try:
        return json.dumps(normalized_testcases or {}, ensure_ascii=False, default=str).lower()
    except Exception:
        return str(normalized_testcases or '').lower()


def _explicit_mocking_intent(normalized_testcases: dict[str, Any]) -> bool:
    """True only when the testcase itself explicitly asks for mock/stub behavior."""
    text = _normalized_intent_text(normalized_testcases)
    return bool(re.search(r'\b(?:mock|mocked|mocking|stub|stubbed|intercept|simulate\s+(?:the\s+)?(?:api|response|server)|route\.fulfill|setcontent)\b', text, re.I))


def _declared_playwright_scenario_ids(text: str) -> list[str]:
    title_re = re.compile(r"\btest(?:\.(?:skip|only|fixme|fail|slow))?\s*\(\s*([`\"'])((?:(?!\1).){1,500})\1", re.I | re.S)
    id_re = re.compile(r"\b(?:TC|TESTCASE|SCENARIO)_[A-Z0-9_]*\d[A-Z0-9_]*\b", re.I)
    out: list[str] = []
    for _q, title in title_re.findall(text or ''):
        out.extend(m.group(0).upper() for m in id_re.finditer(title))
    return out



_LOCATOR_PROVENANCE_RANK = {
    'testid': 100,
    'test_id': 100,
    'role': 95,
    'label': 90,
    'placeholder': 85,
    'alt': 82,
    'title': 80,
    'text': 70,
    'css': 50,
    'xpath': 30,
    'nth': 10,
    'positional': 10,
}


def _norm_locator_strategy(value: Any) -> str:
    text = re.sub(r'[^a-z0-9]+', '', str(value or '').lower())
    aliases = {
        'testid': 'testid', 'getbytestid': 'testid',
        'role': 'role', 'getbyrole': 'role',
        'label': 'label', 'getbylabel': 'label',
        'placeholder': 'placeholder', 'getbyplaceholder': 'placeholder',
        'alttext': 'alt', 'getbyalttext': 'alt',
        'title': 'title', 'getbytitle': 'title',
        'text': 'text', 'getbytext': 'text',
        'css': 'css', 'xpath': 'xpath', 'nth': 'nth', 'positional': 'positional',
    }
    return aliases.get(text, text)


def _approved_grounded_locators(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect strongest browser-proven locators from normal or failure grounding evidence."""
    evidence_roots: list[dict[str, Any]] = []
    normal = plan.get('browser_grounding_evidence')
    if isinstance(normal, dict):
        evidence_roots.append(normal)
    failure = plan.get('failure_locator_recovery_evidence')
    if isinstance(failure, dict):
        grounding = failure.get('grounding')
        if isinstance(grounding, dict):
            evidence_roots.append(grounding)
    best: dict[str, dict[str, Any]] = {}
    for evidence in evidence_roots:
        for scenario in list(evidence.get('scenarios') or []):
            if not isinstance(scenario, dict):
                continue
            for step in list(scenario.get('steps') or []):
                if not isinstance(step, dict):
                    continue
                loc = step.get('locator') or {}
                if not isinstance(loc, dict):
                    continue
                approval = loc.get('approval') or {}
                approved = bool(loc.get('approved')) or bool(isinstance(approval, dict) and approval.get('approved')) or bool(step.get('ok'))
                value = str(loc.get('value') or '').strip()
                strategy = _norm_locator_strategy(loc.get('strategy'))
                if not approved or not value or strategy not in _LOCATOR_PROVENANCE_RANK:
                    continue
                item = {
                    'strategy': strategy,
                    'value': value,
                    'role': str(loc.get('role') or '').strip(),
                    'playwright_expression': str(loc.get('playwright_expression') or '').strip(),
                    'stability_score': loc.get('stability_score'),
                    'scenario_id': str(scenario.get('scenario_id') or scenario.get('id') or '').strip(),
                    'step_index': step.get('step_index'),
                }
                key = value.casefold()
                incumbent = best.get(key)
                if not incumbent or _LOCATOR_PROVENANCE_RANK.get(strategy, 0) > _LOCATOR_PROVENANCE_RANK.get(str(incumbent.get('strategy')), 0):
                    best[key] = item
    return sorted(best.values(), key=lambda x: (-_LOCATOR_PROVENANCE_RANK.get(str(x.get('strategy')), 0), str(x.get('value')).casefold()))


def _generated_locator_definitions(root: Path, changed: list[str]) -> list[dict[str, Any]]:
    """Parse AstraHeal LocatorDefinition-style entries from generated/modified files."""
    out: list[dict[str, Any]] = []
    pair = re.compile(
        r"strategy\s*:\s*['\"](?P<strategy>testId|test_id|role|label|placeholder|alt|title|text|css|xpath)['\"]"
        r"(?P<body>.{0,600}?)value\s*:\s*['\"](?P<value>[^'\"]+)['\"]",
        re.I | re.S,
    )
    for rel in sorted(set(changed)):
        if not rel.endswith(('.ts', '.tsx', '.js', '.mjs', '.cjs')):
            continue
        path = root / rel
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except Exception:
            continue
        for match in pair.finditer(text):
            out.append({
                'file': rel,
                'strategy': _norm_locator_strategy(match.group('strategy')),
                'value': match.group('value').strip(),
            })
    return out


def _locator_provenance_violations(root: Path, changed: list[str], plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Reject proven semantic-locator downgrades when the same target is persisted weaker."""
    approved = _approved_grounded_locators(plan)
    if not approved:
        return []
    generated = _generated_locator_definitions(root, changed)
    if not generated:
        return []
    violations: list[dict[str, Any]] = []
    by_value: dict[str, list[dict[str, Any]]] = {}
    for item in generated:
        by_value.setdefault(str(item.get('value') or '').casefold(), []).append(item)
    for proven in approved:
        proven_strategy = str(proven.get('strategy') or '')
        proven_rank = _LOCATOR_PROVENANCE_RANK.get(proven_strategy, 0)
        # Only enforce meaningful semantic improvements. Generic text itself is not a
        # reason to reject a framework-compatible locator.
        if proven_rank < _LOCATOR_PROVENANCE_RANK['placeholder']:
            continue
        for persisted in by_value.get(str(proven.get('value') or '').casefold(), []):
            persisted_strategy = str(persisted.get('strategy') or '')
            persisted_rank = _LOCATOR_PROVENANCE_RANK.get(persisted_strategy, 0)
            if persisted_rank >= proven_rank:
                continue
            violations.append({
                'file': persisted.get('file'),
                'rule': 'grounded_locator_strategy_downgrade',
                'target': proven.get('value'),
                'browser_proven_strategy': proven_strategy,
                'persisted_strategy': persisted_strategy,
                'browser_proven_role': proven.get('role') or '',
                'browser_proven_expression': proven.get('playwright_expression') or '',
                'stability_score': proven.get('stability_score'),
                'reason': 'Generated locator downgraded a stronger browser-approved semantic locator for the same target.',
                'fix': 'Persist the strongest framework-compatible approved semantic locator (testId/role/label/placeholder), keeping weaker text/CSS only as a proven fallback.',
            })
    return violations



def _parse_feature_scenarios(text: str) -> list[dict[str, Any]]:
    scenarios: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for raw in (text or '').splitlines():
        m = re.match(r'^\s*(Scenario(?: Outline)?)\s*:\s*(.+?)\s*$', raw, re.I)
        if m:
            current = {'kind': m.group(1), 'title': m.group(2).strip(), 'steps': []}
            scenarios.append(current)
            continue
        sm = re.match(r'^\s*(Given|When|Then|And|But)\s+(.+?)\s*$', raw, re.I)
        if sm and current is not None:
            current['steps'].append({'keyword': sm.group(1), 'text': sm.group(2).strip()})
    return scenarios


def _scenario_similarity(expected: dict[str, Any], generated_title: str) -> float:
    title = str(expected.get('title') or '').strip()
    sid = str(expected.get('id') or expected.get('scenario_id') or '').strip()
    g = re.sub(r'\s+', ' ', str(generated_title or '')).strip()
    if sid and sid.casefold() in g.casefold():
        return 1.0
    a = re.sub(r'[^a-z0-9]+', ' ', title.casefold()).strip()
    b = re.sub(r'[^a-z0-9]+', ' ', g.casefold()).strip()
    if not a or not b:
        return 0.0
    seq = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    overlap = len(ta & tb) / max(1, len(ta | tb))
    return max(seq, overlap)


def _cucumber_scenario_fidelity(root: Path, changed: list[str], normalized_testcases: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    expected = [x for x in (normalized_testcases.get('scenarios') or []) if isinstance(x, dict)]
    feature_files = [str(x).replace('\\', '/') for x in changed if str(x).lower().endswith('.feature') and (root / x).exists()]
    if not expected or not feature_files:
        return {'checked': False, 'violations': [], 'warnings': [], 'expected_count': len(expected), 'generated_count': 0}
    generated: list[dict[str, Any]] = []
    placeholder_hits: list[dict[str, Any]] = []
    for rel in feature_files:
        text = (root / rel).read_text(encoding='utf-8', errors='replace')
        for scenario in _parse_feature_scenarios(text):
            scenario['file'] = rel
            generated.append(scenario)
        if re.search(r'\b(?:TODO|TBD|PLACEHOLDER|DUMMY_VALUE|FIXME)\b', text, re.I):
            placeholder_hits.append({'file': rel, 'rule': 'cucumber_placeholder_or_dummy_business_content'})
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if len(generated) != len(expected):
        violations.append({
            'rule': 'cucumber_scenario_count_mismatch',
            'expected_count': len(expected), 'generated_count': len(generated),
            'generated_titles': [x.get('title') for x in generated],
            'reason': 'Generated Gherkin must preserve the normalized testcase scenario count; extra/missing scenarios are unsupported behavior.',
        })
    unmatched = set(range(len(generated)))
    matches: list[dict[str, Any]] = []
    for exp in expected:
        ranked = sorted((( _scenario_similarity(exp, generated[i].get('title','')), i) for i in unmatched), reverse=True)
        if not ranked or ranked[0][0] < 0.55:
            violations.append({
                'rule': 'cucumber_scenario_not_grounded_in_normalized_source',
                'expected_id': exp.get('id') or exp.get('scenario_id'), 'expected_title': exp.get('title'),
                'reason': 'No generated Cucumber scenario is sufficiently grounded in this normalized testcase scenario.',
            })
            continue
        score, idx = ranked[0]
        unmatched.discard(idx)
        gen = generated[idx]
        matches.append({'expected_id': exp.get('id') or exp.get('scenario_id'), 'expected_title': exp.get('title'), 'generated_title': gen.get('title'), 'file': gen.get('file'), 'similarity': round(score, 4)})
        exp_steps = list(exp.get('steps') or [])
        gen_steps = list(gen.get('steps') or [])
        if exp_steps and len(exp_steps) != len(gen_steps):
            warnings.append({
                'rule': 'cucumber_step_count_differs_from_normalized_source',
                'scenario': exp.get('id') or exp.get('title'),
                'expected_steps': len(exp_steps), 'generated_steps': len(gen_steps),
                'reason': 'Review whether steps were legitimately composed/reused; scenario order and business intent must remain equivalent.',
            })
    if unmatched:
        violations.append({
            'rule': 'cucumber_extra_ungrounded_scenarios',
            'extra': [generated[i].get('title') for i in sorted(unmatched)],
            'reason': 'Generated feature contains scenarios that cannot be mapped to normalized testcase intent.',
        })
    violations.extend(placeholder_hits)
    return {
        'checked': True, 'violations': violations, 'warnings': warnings,
        'expected_count': len(expected), 'generated_count': len(generated), 'matches': matches,
        'feature_files': feature_files,
    }

def _semantic_reality_guard(root: Path, changed: list[str], normalized_testcases: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """Deterministically block false-PASS substitutions for a configured live AUT.

    A live end-to-end testcase must not be "repaired" by replacing the entire AUT
    with generated HTML. Narrow API mocking remains untouched; this guard only
    targets broad page/application replacement unless mocking was explicitly
    requested in the normalized testcase.
    """
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    mocking_allowed = _explicit_mocking_intent(normalized_testcases)
    live_base_url = bool(str((plan.get('runtime') or {}).get('base_url') or '').strip())
    specs: list[tuple[str, str]] = []
    broad_route_re = re.compile(r"(?:\bpage|\bcontext|\bbrowserContext)\.route\s*\(\s*([`\"'])\*\*/\*\1", re.I)
    fulfill_re = re.compile(r"\b(?:route|r)\.fulfill\s*\(", re.I)
    html_payload_re = re.compile(r"(?:contentType\s*:\s*['\"]text/html|<!doctype\s+html|<html\b|<body\b)", re.I)
    set_content_re = re.compile(r"\bpage\.setContent\s*\(", re.I)
    data_html_re = re.compile(r"data:text/html", re.I)

    for rel in sorted(set(changed)):
        if not rel.endswith(('.ts', '.tsx', '.js', '.mjs', '.cjs')):
            continue
        path = root / rel
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except Exception:
            continue
        if rel.endswith(('.spec.ts', '.test.ts', '.spec.tsx', '.test.tsx')):
            specs.append((rel, text))
        synthetic = (
            (broad_route_re.search(text) and fulfill_re.search(text) and html_payload_re.search(text))
            or (live_base_url and set_content_re.search(text))
            or (live_base_url and data_html_re.search(text))
        )
        if synthetic and not mocking_allowed:
            violations.append({
                'file': rel,
                'rule': 'synthetic_aut_replacement_forbidden',
                'reason': 'Generated code replaces the configured live application with synthetic/mock HTML, which can create a false PASS.',
                'fix': 'Keep the real AUT/navigation. Repair the actual browser, locator, authentication, test-data or application failure instead of fulfilling the whole page.',
            })
        elif synthetic:
            warnings.append({'file': rel, 'rule': 'synthetic_aut_replacement_explicitly_requested_by_testcase'})

    expected_all = [str(x.get('id') or '').strip().upper() for x in (normalized_testcases.get('scenarios') or []) if isinstance(x, dict) and str(x.get('id') or '').strip()]
    contract_id_re = re.compile(r'^(?:TC|TESTCASE|SCENARIO)_[A-Z0-9_]*\d[A-Z0-9_]*$', re.I)
    # Preserve compatibility with frameworks that use free-form IDs such as TC1.
    # The exact deterministic scenario-ID contract is applied only when the normalized
    # source uses AstraHeal's explicit testcase/scenario identifier form.
    expected = [x for x in expected_all if contract_id_re.match(x)]
    if len(expected) > 1 and len(expected) == len(expected_all) and specs:
        observed: list[str] = []
        for _rel, text in specs:
            observed.extend(_declared_playwright_scenario_ids(text))
        missing = sorted(set(expected) - set(observed))
        extra = sorted(set(observed) - set(expected))
        duplicates = sorted({x for x in observed if observed.count(x) > 1})
        if missing or extra or duplicates:
            violations.append({
                'rule': 'normalized_scenario_contract_mismatch',
                'expected_scenario_ids': expected,
                'observed_scenario_ids': observed,
                'missing': missing,
                'extra': extra,
                'duplicates': duplicates,
                'reason': 'Generated executable scenarios do not exactly match the normalized testcase contract.',
            })

    locator_provenance = _locator_provenance_violations(root, changed, plan)
    if locator_provenance:
        violations.extend(locator_provenance)

    cucumber_fidelity = _cucumber_scenario_fidelity(root, changed, normalized_testcases, plan)
    if cucumber_fidelity.get('violations'):
        violations.extend(cucumber_fidelity.get('violations') or [])
    if cucumber_fidelity.get('warnings'):
        warnings.extend(cucumber_fidelity.get('warnings') or [])

    return {
        'ok': not violations,
        'mocking_explicitly_requested': mocking_allowed,
        'locator_provenance_checked': bool(_approved_grounded_locators(plan)),
        'locator_provenance_violations': locator_provenance,
        'cucumber_scenario_fidelity': cucumber_fidelity,
        'live_base_url_configured': live_base_url,
        'violations': violations,
        'warnings': warnings,
    }


def _apply_semantic_guard(arch: dict[str, Any], guard: dict[str, Any]) -> dict[str, Any]:
    arch = dict(arch or {})
    arch['semantic_reality_guard'] = guard
    if guard.get('violations'):
        arch.setdefault('violations', []).extend(guard.get('violations') or [])
        arch['ok'] = False
    if guard.get('warnings'):
        arch.setdefault('warnings', []).extend(guard.get('warnings') or [])
    return arch


def _redact(value: str, runtime_env: dict[str, str] | None = None, limit: int = 20000) -> str:
    text = str(value or '')
    for secret in sorted({str(v) for k, v in dict(runtime_env or {}).items() if v and any(x in k.upper() for x in ('PASSWORD','TOKEN','SECRET','KEY'))}, key=len, reverse=True):
        if secret:
            text = text.replace(secret, '[REDACTED]')
    return text[-limit:]


def _playwright_run(root: Path, specs: list[str], module: str, runtime_env: dict[str, str] | None = None) -> dict[str, Any]:
    if not specs:
        return {'ok': False, 'skipped': False, 'reason': 'No generated Playwright spec is available for live execution.'}
    local = root / 'node_modules' / '.bin' / ('playwright.cmd' if os.name == 'nt' else 'playwright')
    test_timeout = max(10000, int(os.getenv('ASTRAHEAL_GENERATED_TEST_TIMEOUT_MS', '30000') or '30000'))
    global_timeout = max(test_timeout + 30000, int(os.getenv('ASTRAHEAL_GENERATED_GLOBAL_TIMEOUT_MS', '90000') or '90000'))
    base = [str(local)] if local.exists() else ['npx', '--no-install', 'playwright']
    runtime_dir = root / '.astraheal' / 'runtime'
    runtime_dir.mkdir(parents=True, exist_ok=True)
    outcome_file = runtime_dir / 'last-generated-playwright-results.json'
    try:
        outcome_file.unlink(missing_ok=True)
    except Exception:
        pass
    cmd = [*base, 'test', *specs, '--workers=1', '--retries=0', '--max-failures=1', '--reporter=line,json', f'--timeout={test_timeout}', f'--global-timeout={global_timeout}']
    if module:
        cmd.append(f'--project={module}')
    progress("Execution", f"Starting generated Playwright spec immediately: {', '.join(specs)}", 72, force=True)
    last_detail = {'text': ''}
    ansi = re.compile(r'\x1b\[[0-9;]*m')
    def execution_line(line: str) -> None:
        text = ansi.sub('', str(line or '')).strip()
        if not text:
            return
        low = text.lower()
        useful = text.startswith('Running ') or bool(re.search(r'\[\d+/\d+\]', text)) or low.endswith(' passed') or low.endswith(' failed')
        if useful:
            text = text[:180]
            if text != last_detail['text']:
                last_detail['text'] = text
                progress('Execution', text)
    execution_env = dict(runtime_env or {})
    execution_env['PLAYWRIGHT_JSON_OUTPUT_FILE'] = str(outcome_file.resolve())
    result = run_streaming(
        cmd, cwd=root, timeout=max(45, global_timeout // 1000 + 20), extra_env=execution_env,
        on_stdout_line=execution_line,
        heartbeat_message="Generated Playwright test is still running", heartbeat_seconds=8,
    )
    outcome = parse_playwright_report(outcome_file)
    status = str(outcome.get('status') or ('PASS' if result.get('ok') else 'FAIL'))
    truthful_ok = True if status == 'PASS' else False if status == 'FAIL' else None
    progress("Execution", f"Generated Playwright execution {status.lower()} in {result.get('elapsed_seconds', '?')}s", 88 if status == 'PASS' else 82, force=True)
    return {
        'ok': truthful_ok, 'skipped': status == 'SKIPPED', 'execution_status': status,
        'command': cmd, 'returncode': result.get('returncode'), 'elapsed_seconds': result.get('elapsed_seconds'),
        'passed_count': int(outcome.get('passed') or 0), 'failed_count': int(outcome.get('failed') or 0),
        'skipped_count': int(outcome.get('skipped_count') or 0), 'executed_count': int(outcome.get('executed') or 0),
        'total_count': int(outcome.get('total') or 0), 'reason': str(outcome.get('reason') or ''),
        'skip_reason': str(outcome.get('skip_reason') or ''), 'json_report': str(outcome.get('report_file') or ''),
        'stdout': _redact(result.get('stdout') or '', execution_env),
        'stderr': _redact(result.get('stderr') or '', execution_env),
    }


def _cucumber_run(root: Path, features: list[str], runtime_env: dict[str, str] | None = None) -> dict[str, Any]:
    if not features:
        return {'ok': False, 'skipped': False, 'reason': 'No generated Cucumber feature is available for live execution.'}
    local_names = [
        root / 'node_modules' / '.bin' / ('cucumber-js.cmd' if os.name == 'nt' else 'cucumber-js'),
        root / 'node_modules' / '.bin' / ('cucumber.cmd' if os.name == 'nt' else 'cucumber'),
    ]
    local = next((x for x in local_names if x.exists()), None)
    cmd = [str(local), *features] if local else ['npx', '--no-install', 'cucumber-js', *features]
    progress("Execution", f"Starting generated Cucumber feature immediately: {', '.join(features)}", 72, force=True)
    result = run_streaming(cmd, cwd=root, timeout=1200, extra_env=runtime_env, heartbeat_message="Generated Cucumber test is still running", heartbeat_seconds=8)
    progress("Execution", f"Generated Cucumber execution {'passed' if result.get('ok') else 'failed'} in {result.get('elapsed_seconds', '?')}s", 88 if result.get('ok') else 82, force=True)
    return {
        'ok': bool(result.get('ok')), 'skipped': False, 'command': cmd, 'returncode': result.get('returncode'),
        'elapsed_seconds': result.get('elapsed_seconds'),
        'stdout': _redact(result.get('stdout') or '', runtime_env),
        'stderr': _redact(result.get('stderr') or '', runtime_env),
    }


def _runner_execute(root: Path, changed: list[str], plan: dict[str, Any], runtime_env: dict[str, str] | None = None) -> dict[str, Any]:
    runner = str(plan.get('runner_mode') or (plan.get('framework_contract') or {}).get('runner_mode') or 'playwright_test')
    requested = str(plan.get('requested_output_mode') or 'playwright')
    specs = [rel for rel in changed if rel.endswith(('.spec.ts', '.test.ts', '.spec.tsx', '.test.tsx'))]
    features = [rel for rel in changed if rel.endswith('.feature')]
    module = str(plan.get('module') or '') if str(plan.get('framework_family')) == 'racpad_enterprise_playwright' else ''
    checks: dict[str, Any] = {}
    if requested in {'playwright', 'both'} or (runner in {'playwright_test', 'hybrid'} and specs):
        checks['playwright_run'] = _playwright_run(root, specs, module, runtime_env)
    if requested in {'cucumber', 'both'} or (runner in {'cucumber_js', 'hybrid'} and features):
        checks['cucumber_run'] = _cucumber_run(root, features, runtime_env)
    if not checks:
        return {'ok': False, 'checks': {}, 'reason': 'No generated runner artifact was available for live execution.'}
    failed = [name for name, value in checks.items() if value.get('ok') is False]
    return {'ok': not failed, 'checks': checks, 'failed_checks': failed, 'runner_mode': runner, 'requested_output_mode': requested}


def _codex_generate_call(prompt: str, *, cwd: Path, codex_env: dict[str, str] | None = None, model: str = "") -> dict[str, Any]:
    phase = 'repair' if 'repairing only the testcase-scoped files' in prompt.lower() else 'generation'
    kwargs: dict[str, Any] = {}
    if codex_env:
        kwargs['extra_env'] = codex_env
    if model:
        kwargs['model'] = model
    # Preserve the historical call shape when no optional overrides are set so
    # existing integrations/mocks remain compatible.
    if not kwargs:
        return codex_exec(prompt, cwd=cwd, sandbox='workspace-write')
    return codex_exec(prompt, cwd=cwd, sandbox='workspace-write', phase=phase, **kwargs)


def _first_failure_reason(value: Any) -> str:
    if isinstance(value, dict):
        for key in ('plain_english_reason', 'first_error', 'error', 'reason'):
            text = str(value.get(key) or '').strip()
            if text:
                return text[:1200]
        for key in ('checks', 'playwright_run', 'cucumber_run', 'playwright_list', 'cucumber_dry_run'):
            nested = value.get(key)
            text = _first_failure_reason(nested)
            if text:
                return text
        stderr = str(value.get('stderr') or '').strip()
        if stderr:
            lines = [x.strip() for x in stderr.splitlines() if x.strip()]
            return (' | '.join(lines[:6]) if lines else stderr)[:1200]
        stdout = str(value.get('stdout') or '').strip()
        if stdout and value.get('ok') is False:
            lines = [x.strip() for x in stdout.splitlines() if x.strip()]
            return (' | '.join(lines[-6:]) if lines else stdout)[:1200]
        for nested in value.values():
            text = _first_failure_reason(nested)
            if text:
                return text
    elif isinstance(value, list):
        for item in value:
            text = _first_failure_reason(item)
            if text:
                return text
    return ''



def _execution_text(execution: dict[str, Any]) -> str:
    chunks: list[str] = []
    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key in ('stdout', 'stderr', 'error', 'reason', 'first_error', 'plain_english_reason'):
                text = str(value.get(key) or '').strip()
                if text:
                    chunks.append(text)
            for nested in value.values():
                if isinstance(nested, (dict, list)):
                    visit(nested)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(execution)
    return '\n'.join(chunks)


def _failed_scenario_ids(execution: dict[str, Any], normalized_testcases: dict[str, Any]) -> list[str]:
    """Best-effort restriction of expensive re-grounding to the scenario(s) that failed."""
    scenarios = list(normalized_testcases.get('scenarios') or []) if isinstance(normalized_testcases, dict) else []
    ids = [str(item.get('id') or item.get('scenario_id') or '').strip() for item in scenarios]
    ids = [item for item in ids if item]
    if len(ids) == 1:
        return ids
    text = _execution_text(execution).lower()
    hits = [sid for sid in ids if sid.lower() in text]
    return hits[:5]


def _compact_failure_grounding(grounding: dict[str, Any]) -> dict[str, Any]:
    """Keep only deterministic locator evidence needed by the one repair prompt."""
    walk = grounding.get('walkthrough') or {}
    scenarios_out: list[dict[str, Any]] = []
    for scenario in list(walk.get('scenarios') or [])[:8]:
        steps_out: list[dict[str, Any]] = []
        for step in list(scenario.get('steps') or [])[:80]:
            loc = step.get('locator') or {}
            approval = loc.get('approval') or {}
            validation = loc.get('validation') or []
            steps_out.append({
                'step_index': step.get('step_index'),
                'original_step': step.get('original_step') or step.get('description') or '',
                'action': step.get('action') or '',
                'status': step.get('status') or '',
                'message': step.get('message') or step.get('reason') or '',
                'locator': {
                    'playwright_expression': loc.get('playwright_expression') or '',
                    'strategy': loc.get('strategy') or '',
                    'role': loc.get('role') or '',
                    'value': loc.get('value') or '',
                    'scope_strategy': loc.get('scope_strategy') or '',
                    'scope_role': loc.get('scope_role') or '',
                    'scope_value': loc.get('scope_value') or '',
                    'frame_selector': loc.get('frame_selector') or '',
                    'stability_score': loc.get('stability_score'),
                    'stability_kind': loc.get('stability_kind') or '',
                    'approved': bool(approval.get('approved', loc.get('ok', False))),
                    'validation': [
                        {k: item.get(k) for k in ('strategy','value','scope_value','frame_selector','count','matches_selected','visible','enabled','actionable','approved','stability_score') if k in item}
                        for item in validation[:8] if isinstance(item, dict)
                    ],
                },
            })
        scenarios_out.append({
            'scenario_id': scenario.get('scenario_id') or scenario.get('id') or '',
            'title': scenario.get('title') or '',
            'ok': scenario.get('ok'),
            'status': scenario.get('status') or '',
            'steps': steps_out,
        })
    return {
        'attempted': bool(grounding.get('attempted')),
        'ok': bool(grounding.get('ok')),
        'partial': bool(grounding.get('partial')),
        'verified_locator_count': walk.get('verified_locator_count', 0),
        'ready_for_generation': walk.get('ready_for_generation'),
        'scenarios': scenarios_out,
        'walkthrough_report_file': grounding.get('walkthrough_report_file') or '',
        'verified_replay_file': grounding.get('verified_replay_file') or '',
    }


def _run_failure_locator_recovery(
    *, root: Path, plan: dict[str, Any], normalized_testcases: dict[str, Any],
    execution: dict[str, Any], runtime_env: dict[str, str] | None, model: str,
) -> dict[str, Any]:
    """Restore v1.4.2 locator rigor only after a locator-related live failure.

    Passing tests do not pay for this browser sweep. On failure this runs the deterministic
    framework-aware walkthrough, including down/up lazy-load scanning, open-shadow traversal,
    frame-aware discovery, candidate stability scoring, uniqueness and actionability proof.
    """
    diagnosis = classify_execution_failure(execution)
    base_url = str((plan.get('runtime') or {}).get('base_url') or '').strip()
    policy = plan.get('browser_grounding_policy') or {}
    if not diagnosis.get('locator_related') or not base_url or policy.get('enabled') is False:
        return {'attempted': False, 'diagnosis': diagnosis, 'reason': 'Deterministic locator recovery was not required for this failure.'}
    selected_ids = _failed_scenario_ids(execution, normalized_testcases)
    storage_state = str((runtime_env or {}).get('ASTRAHEAL_STORAGE_STATE') or '').strip()
    progress('Recovery', 'Locator failure detected; deterministically re-grounding the failing UI step (frames/shadow DOM/down-up scroll)', 84, force=True)
    try:
        from qa_pipeline.agentic.browser_grounded_generation import ground_testcases_for_generation
        grounding = ground_testcases_for_generation(
            framework_path=str(root),
            feature=str(plan.get('feature') or 'feature'),
            provider='deterministic',
            model='',
            base_url=base_url,
            browser_name='chromium',
            headed=False,
            allow_mutating_actions=None,
            max_scenarios=max(1, len(selected_ids) or 5),
            max_steps_per_scenario=150,
            max_intermediate_actions=8,
            manual_takeover_seconds=0,
            action_timeout_seconds=12,
            storage_state=storage_state,
            scenario_ids=selected_ids or None,
        )
        compact = _compact_failure_grounding(grounding)
        verified = int(compact.get('verified_locator_count') or 0)
        progress('Recovery', f'Deterministic browser re-grounding completed; {verified} browser-proven locator(s) collected', 86, force=True)
    except Exception as exc:
        compact = {'attempted': True, 'ok': False, 'partial': False, 'error': f'{type(exc).__name__}: {exc}', 'scenarios': []}

    crawler: dict[str, Any] = {'attempted': False}
    if not compact.get('ok') and int(compact.get('verified_locator_count') or 0) == 0:
        # Secondary evidence only. It does not replace the testcase-aware walkthrough and
        # therefore does not add latency when deterministic grounding already proved a target.
        try:
            progress('Recovery', 'No locator was proven yet; running the read-only dynamic DOM crawler as fallback evidence', 86, force=True)
            from qa_pipeline.agents.phase3_reuse_aware_codegen.dynamic_crawler import crawl_dynamic_page
            routes = dict((plan.get('runtime') or {}).get('routes') or {})
            feature_key = str(plan.get('feature') or '').strip().lower()
            crawl_url = str(routes.get(feature_key) or base_url)
            crawler = crawl_dynamic_page(base_url=crawl_url, feature=str(plan.get('feature') or 'feature'), headed=False, storage_state=storage_state)
        except Exception as exc:
            crawler = {'attempted': True, 'ok': False, 'error': f'{type(exc).__name__}: {exc}'}
    return {'attempted': True, 'diagnosis': diagnosis, 'scenario_ids': selected_ids, 'grounding': compact, 'dynamic_crawler': crawler}

def generate_with_codex(
    framework: str,
    plan: dict[str, Any],
    normalized_testcases: dict[str, Any],
    *,
    allow_foundation_changes: bool = False,
    validate: bool = True,
    runtime_env: dict[str, str] | None = None,
    codex_env: dict[str, str] | None = None,
    require_execution: bool = True,
    max_repair_attempts: int = 1,
    model: str = "",
) -> dict[str, Any]:
    """Architecture-first Codex generation with live execution and manual rollback.

    Generated artifacts are never reverted automatically. When architecture, runner,
    or live execution still fails after the bounded repair attempt, AstraHeal keeps
    the generated/modified files for inspection, records a pending rollback manifest,
    and requires an explicit user rollback command.
    """
    root = Path(framework).expanduser().resolve()
    progress('Preparation', 'Preparing safe rollback boundary', 30, force=True)
    before_git_paths = _git_status_paths(root)
    git_tracked_before = _git_tracked_paths(root) if before_git_paths is not None else None
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
    backup = root / '.aiqa-history' / 'backups' / 'architecture-codex' / stamp
    pre_dirty = set(before_git_paths or set())
    if git_tracked_before is not None:
        # Fast Git path: represent clean tracked files by HEAD without reading them.
        # Only pre-existing dirty/untracked files are hashed/backed up.
        before = {rel: '__ASTRAHEAL_GIT_HEAD__' for rel in git_tracked_before}
        before_meta: dict[str, tuple[int, int]] = {}
        existing_dirty: list[str] = []
        for rel in pre_dirty:
            path = root / rel
            digest = _hash_file(path)
            if digest is None:
                before.pop(rel, None)  # preserve a pre-existing tracked deletion as absent
            else:
                before[rel] = digest
                existing_dirty.append(rel)
        if existing_dirty:
            _copy_baseline(root, existing_dirty, backup)
        snapshot_mode = 'git_clean_fast' if not pre_dirty else 'git_dirty_incremental'
        detail = 'clean repository' if not pre_dirty else f'{len(pre_dirty)} pre-existing changed path(s)'
        progress('Preparation', f'Fast Git rollback snapshot ready ({detail}; no full repository copy)', 32, force=True)
    else:
        # Non-Git safety path: preserve every byte that existed before Codex.
        before, before_meta = _tracked_files_with_meta(root)
        _copy_baseline(root, list(before), backup)
        snapshot_mode = 'conservative_backup'
        progress('Preparation', f'Conservative non-Git rollback snapshot ready ({len(before)} files)', 32, force=True)

    prompt = architecture_prompt(plan, normalized_testcases, allow_foundation_changes=allow_foundation_changes)
    prompt += """

EXECUTION MODE
You are the primary generator, not merely a reviewer. Use learned analog specs as executable architecture examples. Preserve page-object transitions/return values. Use Playwright MCP for live DOM evidence when the AUT is reachable. If an ASTRAHEAL_STORAGE_STATE/PLAYWRIGHT_MCP_STORAGE_STATE is available, use that authenticated browser state instead of asking for or printing passwords. Routes in the runtime plan are approved navigation targets. Modify only the minimum testcase-scoped files needed.

EXECUTABILITY CONTRACT
The generated test is not complete merely because it compiles or is discoverable. It must execute successfully against the configured application. Never guess a new locator when live browser evidence is available. Use existing locator/method evidence first; otherwise use Playwright MCP snapshot/find/generate-locator or the browser-grounding evidence supplied in the plan. Treat MCP snapshot refs only as temporary handles, never permanent selectors. Prefer explicit test-id, role+accessible name, label, stable application id, placeholder, alt/title, stable href/custom data attribute, then text; structural CSS/XPath are last-resort browser-proven fallbacks. If a locator cannot be proven unique/visible/actionable from existing framework code or live DOM/MCP evidence, report it as unresolved instead of inventing a brittle selector.
"""
    prompt_chars = len(prompt)
    progress("Generation", f"Compact Codex plan prepared ({prompt_chars:,} characters)", 42, force=True)
    codex = (_codex_generate_call(prompt, cwd=root, codex_env=codex_env, model=model) if model else _codex_generate_call(prompt, cwd=root, codex_env=codex_env))
    repair_attempts: list[dict[str, Any]] = []

    def evaluate() -> tuple[dict[str, str], list[str], list[str], list[str], dict[str, Any], dict[str, Any], dict[str, Any]]:
        after_now, changed_now = _after_state_fast(root, before, before_git_paths, before_meta)
        naming_fix = _enforce_user_spec_name(root, before, after_now, changed_now, plan)
        after_now = naming_fix.get('after') or after_now
        changed_now = list(naming_fix.get('changed_files') or changed_now)
        browser_channel_guard = _ensure_execution_browser_channel(root, changed_now, plan)
        if browser_channel_guard.get('applied'):
            after_now, changed_now = _after_state_fast(root, before, before_git_paths, before_meta)
        created_now = sorted(rel for rel in changed_now if rel not in before)
        modified_now = sorted(rel for rel in changed_now if rel in before)
        module = str(plan.get('module') or '')
        family = str(plan.get('framework_family') or '')
        arch = validate_changed_paths(root, changed_now, module, family, framework_contract=plan.get('framework_contract') or {})
        arch = _apply_semantic_guard(arch, _semantic_reality_guard(root, changed_now, normalized_testcases, plan))
        naming_validation = _validate_user_naming(root, before, changed_now, plan)
        if not naming_fix.get('ok') or not naming_validation.get('ok'):
            arch.setdefault('violations', []).extend(naming_validation.get('issues') or [])
            if not naming_fix.get('ok'):
                arch.setdefault('violations', []).append({'rule': naming_fix.get('reason'), 'expected': naming_fix.get('expected_spec_path'), 'actual': naming_fix.get('actual_generated_specs') or []})
            arch['ok'] = False
        arch['generation_naming'] = naming_validation
        arch['spec_renamed_from'] = naming_fix.get('renamed_from') or ''
        arch['browser_channel_guard'] = browser_channel_guard
        foundation = [rel for rel in changed_now if _foundation_change(rel)]
        if foundation and not allow_foundation_changes:
            selective = _restore_selected_to_baseline(root, foundation, before, backup, snapshot_mode, pre_dirty)
            # Recompute state after restoring only forbidden foundation paths. Testcase/page/locator
            # files remain in place even if later validation/execution fails.
            after_now, changed_now = _after_state_fast(root, before, before_git_paths, before_meta)
            created_now = sorted(rel for rel in changed_now if rel not in before)
            modified_now = sorted(rel for rel in changed_now if rel in before)
            arch = validate_changed_paths(root, changed_now, module, family, framework_contract=plan.get('framework_contract') or {})
            arch = _apply_semantic_guard(arch, _semantic_reality_guard(root, changed_now, normalized_testcases, plan))
            arch.setdefault('warnings', []).append({
                'rule': 'unauthorized_framework_foundation_changes_auto_restored',
                'files': foundation,
                'restore': selective,
            })
            if selective.get('errors'):
                arch.setdefault('violations', []).append({'rule': 'foundation_restore_failed', 'details': selective.get('errors')})
                arch['ok'] = False
        discovery_now = {'ok': None, 'skipped': True, 'reason': 'Validation disabled.'}
        execution_now = {'ok': None, 'skipped': True, 'reason': 'Execution disabled.'}
        if validate and arch.get('ok'):
            discovery_now = _runner_validation(root, changed_now, plan, fast_live_execution=bool(require_execution))
            if discovery_now.get('ok') and require_execution:
                expected = _expected_spec_path(plan)
                if expected:
                    progress('Execution', f'Fast guard passed; executing {expected} now', 70, force=True)
                execution_now = _runner_execute(root, changed_now, plan, runtime_env)
        return after_now, changed_now, created_now, modified_now, arch, discovery_now, execution_now

    after, changed, created, modified, architecture_validation, discovery, execution = evaluate()
    initial_failure_diagnosis = classify_execution_failure(execution) if execution.get('ok') is False else {}
    failure_locator_recovery: dict[str, Any] = {'attempted': False}

    # Bounded self-correction: only when generation/discovery succeeded but live
    # browser execution proved the new test is not executable. Locator-related failures
    # first receive the deterministic browser rigor used by the earlier v1.4.2 path.
    # Passing tests stay on the fast v1.4.6/v1.4.7 hot path.
    for attempt in range(1, max(0, int(max_repair_attempts)) + 1):
        if not (codex.get('ok') and architecture_validation.get('ok') and discovery.get('ok') and require_execution and execution.get('ok') is False):
            break
        diagnosis = classify_execution_failure(execution)
        if attempt == 1 and diagnosis.get('locator_related'):
            failure_locator_recovery = _run_failure_locator_recovery(
                root=root, plan=plan, normalized_testcases=normalized_testcases,
                execution=execution, runtime_env=runtime_env, model=model,
            )
            # Feed the browser-proven recovery evidence into the deterministic post-repair
            # guard as well as the Codex repair prompt. This prevents a repair from
            # downgrading an already-approved semantic locator for the same target.
            plan['failure_locator_recovery_evidence'] = failure_locator_recovery
        evidence = _redact(json.dumps(execution, ensure_ascii=False, default=str), runtime_env, limit=8000)
        recovery_evidence = _redact(json.dumps(failure_locator_recovery, ensure_ascii=False, default=str), runtime_env, limit=14000) if failure_locator_recovery.get('attempted') else '{}'
        repair_prompt = f"""
You are repairing only the testcase-scoped files you just generated for AstraHeal.
Live execution failed. Use the simple diagnosis, deterministic browser evidence, and Playwright MCP/live DOM to identify the exact cause.

LOCATOR RECOVERY CONTRACT
- Existing framework methods/locators remain first priority.
- For a locator failure, prefer an APPROVED deterministic locator from FAILURE RE-GROUNDING EVIDENCE. It has already been checked against the intended live element for uniqueness, visibility and Playwright actionability.
- If a direct role/text/test-id is duplicated, scope it to the proven row/card/dialog/form/region using a stable test id, stable id, or semantic ancestor role + text. Prefer locator chaining/filtering over nth()/positional selectors.
- Respect frame_selector evidence and use frameLocator when the control is inside an iframe. Playwright locators pierce open Shadow DOM; do not convert temporary DOM/MCP refs into permanent selectors.
- Never persist data-astraheal-walkthrough-id or MCP refs such as e18.
- Do not use force:true to hide a locator/actionability problem.
- If no deterministic candidate is approved, use Playwright MCP browser_find for the failing target before requesting a broader snapshot; then use browser_generate_locator/browser_verify_element_visible when available and prove the replacement before editing.
- Do not modify framework foundation files unless already approved. Do not print, persist, or request raw credentials.
- REAL-AUT FIDELITY: Never make a failing live UI testcase pass by replacing the configured application with page.route/context.route + route.fulfill HTML, page.setContent(), data:text/html, a locally invented page, or synthetic business content unless the normalized testcase explicitly requires mocking/stubbing. Fix the real failure or leave it failed with evidence.
- LOCATOR PROVENANCE: When approved browser evidence contains a stronger compatible semantic locator (testId/role/label/placeholder), keep that as the primary locator rather than downgrading to generic text/CSS. Use a proven semantic fallback only when the framework supports locator fallbacks.
- CUCUMBER FIDELITY: If this is a Cucumber/hybrid framework, preserve discovered feature/step roots, existing World/hooks and Cucumber config/transpilation. Reuse existing step expressions/page methods first; do not create duplicate step definitions or parallel `features/steps/world/hooks` folders. Never repair a Cucumber failure by weakening/removing a required Gherkin scenario or inventing Examples/test data.

SIMPLE FAILURE DIAGNOSIS
{json.dumps(diagnosis, indent=2, ensure_ascii=False)}

CHANGED FILES
{json.dumps(changed, indent=2)}

FAILURE RE-GROUNDING EVIDENCE
{recovery_evidence}

LIVE EXECUTION EVIDENCE
{evidence}

Apply the minimum deterministic fix. Do not claim success; AstraHeal will independently rerun the exact generated test once.
""".strip()
        progress('Repair', f'One bounded Codex repair is starting (attempt {attempt}/{max(1, int(max_repair_attempts))})', 90, force=True)
        repair = (_codex_generate_call(repair_prompt, cwd=root, codex_env=codex_env, model=model) if model else _codex_generate_call(repair_prompt, cwd=root, codex_env=codex_env))
        after, changed, created, modified, architecture_validation, discovery, execution = evaluate()
        repair_attempts.append({
            'attempt': attempt,
            'codex_ok': bool(repair.get('ok')),
            'changed_files_after_attempt': changed,
            'runner_validation_ok': discovery.get('ok'),
            'execution_ok': execution.get('ok'),
        })
        if not repair.get('ok'):
            break

    execution_required_ok = (not require_execution) or execution.get('ok') is True
    ok = bool(codex.get('ok')) and bool(architecture_validation.get('ok')) and (not validate or discovery.get('ok') is not False) and execution_required_ok

    failure_reasons: list[str] = []
    if not codex.get('ok'):
        failure_reasons.append(str(codex.get('error') or codex.get('message') or 'Codex generation did not complete successfully.'))
    if not architecture_validation.get('ok'):
        violations = architecture_validation.get('violations') or []
        synthetic = next((v for v in violations if isinstance(v, dict) and v.get('rule') == 'synthetic_aut_replacement_forbidden'), None)
        scenario_mismatch = next((v for v in violations if isinstance(v, dict) and v.get('rule') == 'normalized_scenario_contract_mismatch'), None)
        if synthetic:
            failure_reasons.append('Faithfulness guard blocked a false PASS: generated code replaced the configured live application with synthetic/mock HTML. The real AUT must remain under test; repair the real browser, locator, authentication, test-data or application failure instead.')
        elif scenario_mismatch:
            failure_reasons.append('Faithfulness guard found a testcase mismatch: generated executable scenarios do not exactly match the normalized testcase IDs/order contract.')
        elif any(isinstance(v, dict) and str(v.get('rule','')).startswith('cucumber_scenario_') for v in violations):
            failure_reasons.append('BDD faithfulness guard found a Cucumber scenario mismatch: generated Gherkin contains missing, extra, or ungrounded scenarios compared with the normalized testcase.')
        elif any(isinstance(v, dict) and v.get('rule') == 'duplicate_cucumber_step_expression' for v in violations):
            failure_reasons.append('Cucumber validation found a duplicate/ambiguous step expression. Reuse the existing step definition instead of creating another matching expression.')
        elif any(isinstance(v, dict) and v.get('rule') in {'step_definition_outside_discovered_cucumber_root','feature_outside_discovered_cucumber_root'} for v in violations):
            failure_reasons.append("Cucumber layout validation failed: generated BDD files were placed outside the framework's discovered feature/step-definition roots.")
        elif any(isinstance(v, dict) and v.get('rule') == 'cucumber_step_must_preserve_existing_world_hooks' for v in violations):
            failure_reasons.append("Cucumber lifecycle validation failed: a generated step file tried to redefine the framework's existing World or hooks. Reuse the existing CustomWorld/hooks contract.")
        else:
            failure_reasons.append('Architecture validation failed' + (f': {violations[0]}' if violations else '.'))
    if validate and discovery.get('ok') is False:
        failure_reasons.append(_first_failure_reason(discovery) or 'Runner validation failed.')
    final_failure_diagnosis = classify_execution_failure(execution) if execution.get('ok') is False else {}
    if execution.get('execution_status') == 'SKIPPED':
        final_failure_diagnosis = {
            'category': 'test_skipped', 'locator_related': False,
            'simple_reason': str(execution.get('skip_reason') or execution.get('reason') or 'The generated testcase was skipped before its test body executed.'),
            'suggested_fix': 'Provide the missing prerequisite/test data or remove the generated skip condition only when the prerequisite is genuinely satisfied.',
        }
    if final_failure_diagnosis.get('locator_related') and failure_locator_recovery.get('attempted'):
        proven = int(((failure_locator_recovery.get('grounding') or {}).get('verified_locator_count') or 0))
        if proven > 0:
            final_failure_diagnosis['suggested_fix'] = (
                str(final_failure_diagnosis.get('suggested_fix') or '').rstrip('.')
                + '. AstraHeal also found browser-proven locator evidence during deterministic re-grounding; compare the failing page-object method with the approved locator shown in the Codegen report.'
            ).lstrip('. ')
        else:
            final_failure_diagnosis['suggested_fix'] = (
                str(final_failure_diagnosis.get('suggested_fix') or '').rstrip('.')
                + '. AstraHeal could not prove a unique durable locator after frame, open-Shadow-DOM and down/up scroll scanning; verify the route/auth/test-data state or add a stable application test id.'
            ).lstrip('. ')
    if require_execution and execution.get('ok') is False:
        failure_reasons.append(str(final_failure_diagnosis.get('simple_reason') or _first_failure_reason(execution) or 'Generated test execution failed.'))
    elif require_execution and execution.get('execution_status') == 'SKIPPED':
        failure_reasons.append(str(final_failure_diagnosis.get('simple_reason') or execution.get('reason') or 'Generated test was skipped.'))
    failure_reasons = [x.strip() for x in failure_reasons if str(x).strip()]

    rollback_manifest = ''
    rollback = {'performed': False, 'pending': False, 'user_confirmation_required': False}
    if not ok:
        pending = {
            'schema_version': 'astraheal.pending-rollback/v1',
            'framework': str(root),
            'engine': 'architecture_codex',
            'created_at': datetime.now(timezone.utc).isoformat(),
            'snapshot_mode': snapshot_mode,
            'backup_dir': str(backup),
            'attempted_changed_files': changed,
            'created_files': created,
            'modified_files': modified,
            'pre_existing_dirty_files': sorted(pre_dirty),
            'failure_reasons': failure_reasons,
            'instruction': 'Generated files were retained. Run the explicit rollback command only after user approval.',
        }
        pending_path = root / '.astraheal' / 'pending-rollback.json'
        pending_path.parent.mkdir(parents=True, exist_ok=True)
        pending_path.write_text(json.dumps(pending, indent=2, ensure_ascii=False), encoding='utf-8')
        rollback_manifest = str(pending_path)
        rollback = {
            'performed': False, 'pending': True, 'user_confirmation_required': True,
            'manifest': rollback_manifest,
            'command': f'scripts\\rollback.cmd --framework "{root}"',
            'reason': 'Automatic rollback is disabled. Generated/modified files are retained for inspection until the user explicitly requests rollback.',
        }

    module = str(plan.get('module') or '')
    result = {
        'ok': ok,
        'engine': 'architecture_codex',
        'framework': str(root),
        'module': module,
        'codex': codex,
        'changed_files': changed,
        'attempted_changed_files': changed,
        'created_files': created,
        'modified_files': modified,
        'architecture_validation': architecture_validation,
        'runner_validation': discovery,
        'runtime_execution': execution,
        'execution_status': str(execution.get('execution_status') or ('PASS' if execution.get('ok') is True else 'FAIL' if execution.get('ok') is False else 'SKIPPED' if execution.get('skipped') else 'UNKNOWN')),
        'initial_failure_diagnosis': initial_failure_diagnosis,
        'failure_diagnosis': final_failure_diagnosis,
        'failure_locator_recovery': failure_locator_recovery,
        'repair_attempts': repair_attempts,
        'performance': {'codex_prompt_characters': prompt_chars, 'codex_elapsed_seconds': codex.get('elapsed_seconds'), 'snapshot_mode': snapshot_mode},
        'playwright_discovery': (discovery.get('checks') or {}).get('playwright_list', discovery if discovery.get('skipped') else {'ok': None, 'skipped': True, 'reason': 'Playwright runner was not required for this output.'}),
        'cucumber_discovery': (discovery.get('checks') or {}).get('cucumber_dry_run', {'ok': None, 'skipped': True, 'reason': 'Cucumber runner was not required for this output.'}),
        'rollback': rollback,
        'rollback_manifest': rollback_manifest,
        'failure_reasons': failure_reasons,
        'backup_dir': str(backup),
        'message': (
            'Codex generated the testcase, adaptive architecture/runner gates passed, and the generated test executed successfully.'
            if ok else
            ('Generation completed, but the selected testcase was SKIPPED before its test body executed. Generated/modified files were kept for inspection.'
             if execution.get('execution_status') == 'SKIPPED' else
             'Generation did not fully pass after the bounded repair attempt. Generated/modified files were kept for inspection; rollback requires explicit user approval.')
        ),
    }
    artifact = ARTIFACTS / 'architecture-codegen' / f"{re.sub(r'[^a-z0-9_-]+','-',str(plan.get('feature') or 'feature').lower())}-{module or 'auto'}-{stamp}.json"
    write_json(artifact, result)
    result['audit_artifact'] = str(artifact)
    return result

