from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _walk_suites(suites: list[dict[str, Any]] | None):
    for suite in suites or []:
        for spec in suite.get('specs') or []:
            yield spec
        yield from _walk_suites(suite.get('suites') or [])


def _annotation_reason(test: dict[str, Any]) -> str:
    annotations = list(test.get('annotations') or [])
    for result in test.get('results') or []:
        if isinstance(result, dict):
            annotations.extend(result.get('annotations') or [])
    for ann in annotations:
        if not isinstance(ann, dict):
            continue
        if str(ann.get('type') or '').lower() in {'skip', 'fixme'}:
            text = str(ann.get('description') or '').strip()
            if text:
                return text
    return ''


def _first_error(test: dict[str, Any]) -> str:
    for result in test.get('results') or []:
        if not isinstance(result, dict):
            continue
        errors = list(result.get('errors') or [])
        if result.get('error'):
            errors.append(result.get('error'))
        for err in errors:
            if isinstance(err, dict):
                text = str(err.get('message') or err.get('value') or err.get('stack') or '').strip()
            else:
                text = str(err or '').strip()
            if text:
                return text
    return ''


def parse_playwright_report(path: str | Path) -> dict[str, Any]:
    """Return a truthful test-level PASS/FAIL/SKIPPED outcome from Playwright JSON."""
    report_path = Path(path)
    if not report_path.exists():
        return {'available': False, 'status': 'UNKNOWN', 'passed': 0, 'failed': 0, 'skipped_count': 0,
                'executed': 0, 'total': 0, 'reason': 'Playwright JSON execution report was not created.'}
    try:
        data = json.loads(report_path.read_text(encoding='utf-8', errors='replace'))
    except Exception as exc:
        return {'available': False, 'status': 'UNKNOWN', 'passed': 0, 'failed': 0, 'skipped_count': 0,
                'executed': 0, 'total': 0, 'reason': f'Playwright JSON execution report could not be read: {type(exc).__name__}: {exc}'}

    passed = failed = skipped = flaky = 0
    first_skip = ''
    first_failure = ''
    titles: list[dict[str, str]] = []
    for spec in _walk_suites(data.get('suites') or []):
        spec_file = str(spec.get('file') or '')
        spec_title = str(spec.get('title') or '')
        for test in spec.get('tests') or []:
            results = [r for r in (test.get('results') or []) if isinstance(r, dict)]
            statuses = [str(r.get('status') or '').lower() for r in results if r.get('status')]
            test_status = str(test.get('status') or test.get('outcome') or '').lower()
            if test_status:
                statuses.append(test_status)
            if any(s in {'failed', 'timedout', 'timed out', 'interrupted'} for s in statuses):
                status = 'failed'; failed += 1
                first_failure = first_failure or _first_error(test)
            elif any(s == 'flaky' for s in statuses):
                status = 'passed'; passed += 1; flaky += 1
            elif any(s in {'passed', 'expected'} for s in statuses):
                status = 'passed'; passed += 1
            elif any(s == 'skipped' for s in statuses) or str(test.get('expectedStatus') or '').lower() == 'skipped':
                status = 'skipped'; skipped += 1
                first_skip = first_skip or _annotation_reason(test)
            else:
                # If Playwright emitted the test but no runnable result, it did not execute.
                status = 'skipped'; skipped += 1
                first_skip = first_skip or 'Playwright reported the testcase but did not execute its body.'
            titles.append({'file': spec_file, 'title': spec_title, 'status': status})

    total = passed + failed + skipped
    executed = passed + failed
    if failed:
        status = 'FAIL'
        reason = first_failure or f'{failed} testcase(s) failed during Playwright execution.'
    elif passed:
        status = 'PASS'
        reason = f'{passed} testcase(s) executed successfully.'
        if skipped:
            reason += f' {skipped} additional testcase(s) were skipped.'
    elif skipped:
        status = 'SKIPPED'
        reason = first_skip or f'All {skipped} selected testcase(s) were skipped before their test bodies executed.'
    else:
        status = 'FAIL'
        reason = 'Playwright did not report any runnable testcase for the generated spec.'

    stats = data.get('stats') if isinstance(data.get('stats'), dict) else {}
    return {
        'available': True, 'status': status, 'passed': passed, 'failed': failed, 'skipped_count': skipped,
        'flaky': flaky, 'executed': executed, 'total': total, 'reason': reason, 'skip_reason': first_skip,
        'failure_reason': first_failure, 'tests': titles, 'stats': stats, 'report_file': str(report_path),
    }
