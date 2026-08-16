from __future__ import annotations
from html import escape
from pathlib import Path
from typing import Any
from .common import ARTIFACTS, write_json


def _walk_for_result(payload: dict[str, Any]) -> dict[str, Any]:
    cur = payload
    for _ in range(5):
        if not isinstance(cur, dict): break
        if any(k in cur for k in ('runtime_execution','changed_files','attempted_changed_files','generation_engine_selected')):
            return cur
        nxt = None
        for key in ('payload','data','result'):
            if isinstance(cur.get(key), dict): nxt = cur[key]; break
        if nxt is None: break
        cur = nxt
    return cur if isinstance(cur, dict) else {}


def _reports(framework: str) -> list[str]:
    if not framework: return []
    root=Path(framework)
    out=[]
    for rel in ('playwright-report/index.html','reports/playwright-report/index.html','reports/enterprise/enterprise-report.html'):
        p=root/rel
        if p.exists(): out.append(str(p.resolve()))
    return out


def emit_generation_handoff(payload: dict[str, Any], artifact_path: str, feature: str) -> int:
    artifact = write_json(artifact_path, payload)
    result = _walk_for_result(payload)
    ok = bool(result.get('ok', payload.get('ok', False)))
    changed = result.get('changed_files') or result.get('source_files') or []
    attempted = result.get('attempted_changed_files') or []
    execution = result.get('runtime_execution') or {}
    repairs = result.get('repair_attempts') or []
    framework = result.get('framework') or payload.get('framework_path') or ''
    reports = _reports(str(framework))
    files = changed if ok else attempted
    report_dir = ARTIFACTS / 'reports' / 'codegen'; report_dir.mkdir(parents=True, exist_ok=True)
    report = report_dir / f'{feature}-generation-summary.html'
    execution_status = str(execution.get('execution_status') or ('PASS' if execution.get('ok') is True else 'FAIL' if execution.get('ok') is False else 'SKIPPED' if execution.get('skipped') else 'UNKNOWN')).upper()
    if execution_status == 'SKIPPED':
        status = 'SKIPPED - FILES RETAINED'
    elif execution_status == 'PASS' and ok:
        status = 'PASS'
    else:
        status = 'FAILED - FILES RETAINED'
    file_html = ''.join('<li>'+escape(str(x))+'</li>' for x in files) or '<li>No source file was changed.</li>'
    report_html = ''.join('<li>'+escape(x)+'</li>' for x in reports) or '<li>Use the target framework Playwright/Cucumber report directory if configured.</li>'
    diagnosis = result.get('failure_diagnosis') or {}
    simple_reason = str(diagnosis.get('simple_reason') or '').strip()
    suggested_fix = str(diagnosis.get('suggested_fix') or '').strip()
    failure_html = ''
    if not ok or execution_status == 'SKIPPED':
        failure_html = (f'<h2>Failure reason</h2><p>{escape(simple_reason or "See the execution report for the exact failing step.")}</p>'
                        f'<p><b>Suggested fix:</b> {escape(suggested_fix or "Review the failing generated page method and Playwright report.")}</p>')
    report.write_text('<!doctype html><html><head><meta charset="utf-8"><title>AstraHeal Codegen Summary</title></head><body>'
                      f'<h1>AstraHeal Codegen - {escape(feature)}</h1><p><b>Status:</b> {status}</p>'
                      f'<p><b>Repair attempts:</b> {len(repairs)}</p>{failure_html}<h2>Generated/attempted files</h2><ul>{file_html}</ul>'
                      f'<h2>Reports</h2><ul>{report_html}</ul><p><b>Full audit JSON:</b> {escape(str(artifact))}</p></body></html>', encoding='utf-8')
    print('')
    print('AstraHeal Codegen result')
    print('------------------------')
    print(f'Status     : {status}')
    if files: print(f'Files      : {len(files)} (see report)')
    print(f'Execution  : {execution_status}')
    counts = []
    if execution.get('passed_count') is not None: counts.append(f"{int(execution.get('passed_count') or 0)} passed")
    if execution.get('failed_count') is not None: counts.append(f"{int(execution.get('failed_count') or 0)} failed")
    if execution.get('skipped_count') is not None: counts.append(f"{int(execution.get('skipped_count') or 0)} skipped")
    if counts: print(f'Tests      : {", ".join(counts)}')
    if execution_status == 'SKIPPED':
        reason = str(execution.get('skip_reason') or execution.get('reason') or 'The generated testcase was skipped before its test body executed.')
        print(f'Reason     : {reason[:500]}')
    if repairs: print(f'Repair run : {len(repairs)}')
    if not ok and execution_status != 'SKIPPED':
        diagnosis = result.get('failure_diagnosis') or {}
        reasons = result.get('failure_reasons') or []
        if not reasons:
            arch = result.get('architecture_validation') or {}
            runval = result.get('runner_validation') or result.get('validation') or {}
            for candidate in (arch.get('violations'), runval.get('plain_english_reason'), runval.get('first_error'), execution.get('plain_english_reason'), execution.get('first_error'), execution.get('error')):
                if candidate:
                    reasons.append(str(candidate)); break
        reason = str(diagnosis.get('simple_reason') or (reasons[0] if reasons else 'See report for the exact validation/execution failure.'))
        print(f'Failure    : {reason[:500]}')
        fix = str(diagnosis.get('suggested_fix') or '').strip()
        if fix: print(f'Fix        : {fix[:500]}')
        rb = result.get('rollback') or {}
        print('Rollback   : NOT performed; generated/modified files were kept for inspection.')
        if rb.get('command'): print(f'If wanted  : {rb.get("command")}')
    if execution_status == 'SKIPPED':
        rb = result.get('rollback') or {}
        print('Rollback   : NOT performed; generated/modified files were kept for inspection.')
        if rb.get('command'): print(f'If wanted  : {rb.get("command")}')
    print(f'Report     : {report.resolve()}')
    print(f'Audit JSON : {artifact}')
    if reports: print(f'Playwright : {reports[0]}')
    print('')
    return 0 if ok else 1


def emit_configuration_result(payload: dict[str, Any], artifact_path: str = "") -> int:
    framework = str((payload.get("runtime_profile") or {}).get("framework") or payload.get("framework") or "")
    profile_summary = payload.get("runtime_profile") or {}
    auth = profile_summary.get("auth") or {}
    profile_file = str(profile_summary.get("profile_file") or "")
    if not profile_file and framework:
        profile_file = str((Path(framework) / ".astraheal" / "runtime-profile.json").resolve())
    storage_state = str(auth.get("storage_state_file") or auth.get("storage_state") or "")
    if not storage_state and framework and auth.get("storage_state_configured"):
        storage_state = str((Path(framework) / ".astraheal" / "auth" / "default.storage-state.json").resolve())
    audit = artifact_path
    if not audit:
        outdir = ARTIFACTS / "configuration"; outdir.mkdir(parents=True, exist_ok=True)
        name = Path(framework).name if framework else "framework"
        audit = str((outdir / f"{name}-configuration.json").resolve())
    write_json(audit, payload)
    ok = bool(payload.get("ok"))
    print("")
    print("AstraHeal Codegen configuration")
    print("-------------------------------")
    print(f"Status        : {'PASS' if ok else 'FAILED'}")
    if payload.get("framework_family"): print(f"Framework     : {payload.get('framework_family')}")
    if profile_file: print(f"Runtime profile: {profile_file}")
    if storage_state:
        print(f"Auth state    : {storage_state}")
    else:
        print("Auth state    : not configured (login-free application)")
    print(f"MCP           : {'READY' if (payload.get('playwright_mcp') or {}).get('ok') else 'FAILED'}")
    print(f"Target runtime: {'READY' if (payload.get('runtime_preflight') or {}).get('ok') else 'FAILED'}")
    print(f"Audit JSON    : {audit}")
    print("")
    return 0 if ok else 1
