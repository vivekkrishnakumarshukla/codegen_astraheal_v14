from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any


def _restore_from_git(root: Path, rel: str) -> tuple[bool, str]:
    try:
        proc = subprocess.run(['git', 'show', f'HEAD:{rel}'], cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False)
        if proc.returncode != 0:
            return False, proc.stderr.decode('utf-8', 'replace')[:1000]
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(proc.stdout)
        return True, ''
    except Exception as exc:
        return False, f'{type(exc).__name__}: {exc}'


def rollback_pending(framework: str) -> dict[str, Any]:
    root = Path(framework).expanduser().resolve()
    manifest_path = root / '.astraheal' / 'pending-rollback.json'
    if not manifest_path.exists():
        return {'ok': False, 'reason': 'no_pending_rollback', 'message': 'No pending AstraHeal rollback exists for this framework.'}
    try:
        data = json.loads(manifest_path.read_text(encoding='utf-8'))
    except Exception as exc:
        return {'ok': False, 'reason': 'invalid_pending_rollback', 'message': f'Cannot read pending rollback manifest: {type(exc).__name__}: {exc}'}

    backup = Path(str(data.get('backup_dir') or ''))
    snapshot_mode = str(data.get('snapshot_mode') or '')
    created = [str(x).replace('\\', '/') for x in (data.get('created_files') or [])]
    modified = [str(x).replace('\\', '/') for x in (data.get('modified_files') or [])]
    pre_dirty = set(str(x).replace('\\', '/') for x in (data.get('pre_existing_dirty_files') or []))
    restored: list[str] = []
    deleted: list[str] = []
    errors: list[dict[str, str]] = []

    for rel in created:
        target = root / rel
        try:
            if target.is_file() or target.is_symlink():
                target.unlink(); deleted.append(rel)
        except Exception as exc:
            errors.append({'file': rel, 'error': f'{type(exc).__name__}: {exc}'})

    for rel in modified:
        target = root / rel
        baseline = backup / rel
        if snapshot_mode == 'conservative_backup' or rel in pre_dirty:
            if baseline.exists():
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(baseline, target); restored.append(rel)
                except Exception as exc:
                    errors.append({'file': rel, 'error': f'{type(exc).__name__}: {exc}'})
            else:
                errors.append({'file': rel, 'error': 'Baseline backup is missing.'})
        else:
            ok, err = _restore_from_git(root, rel)
            if ok: restored.append(rel)
            else: errors.append({'file': rel, 'error': err or 'Git restore failed.'})

    if not errors:
        done = root / '.astraheal' / 'last-rollback.json'
        done.write_text(json.dumps({**data, 'rollback_performed': True, 'restored_files': restored, 'deleted_created_files': deleted}, indent=2), encoding='utf-8')
        manifest_path.unlink(missing_ok=True)
    return {
        'ok': not errors,
        'performed': not errors,
        'restored_files': restored,
        'deleted_created_files': deleted,
        'errors': errors,
        'message': 'Pending generated changes were rolled back.' if not errors else 'Rollback was incomplete; review errors before making more changes.',
    }
