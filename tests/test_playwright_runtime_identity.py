from __future__ import annotations
import json
from pathlib import Path

from astra_cli.architecture_codegen import _normalize_playwright_test_identity, _validate_playwright_test_identity
from astra_cli.runtime_preflight import check_playwright_runtime_identity


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def test_rejects_playwright_slash_test_when_framework_uses_at_playwright(tmp_path: Path):
    spec = tmp_path / 'tests' / 'generated' / 'x.spec.ts'
    _write(spec, "import { test, expect } from 'playwright/test';\ntest.describe('x',()=>{});\n")
    result = _validate_playwright_test_identity(tmp_path, ['tests/generated/x.spec.ts'], {'fixture_import':'@playwright/test'})
    assert result['ok'] is False
    assert any(x['rule'] == 'wrong_test_runtime_import' for x in result['issues'])


def test_accepts_framework_canonical_fixture(tmp_path: Path):
    spec = tmp_path / 'src/test/specs/inventory/x.spec.ts'
    _write(spec, "import { test, expect } from '@fixtures/inventory/test-fixture';\ntest('x',async()=>{});\n")
    result = _validate_playwright_test_identity(tmp_path, ['src/test/specs/inventory/x.spec.ts'], {'fixture_import':'@fixtures/inventory/test-fixture'})
    assert result['ok'] is True


def test_runtime_identity_detects_root_version_mismatch(tmp_path: Path, monkeypatch):
    _write(tmp_path / 'node_modules/@playwright/test/package.json', json.dumps({'version':'1.62.0'}))
    _write(tmp_path / 'node_modules/playwright/package.json', json.dumps({'version':'1.61.1'}))
    import astra_cli.runtime_preflight as rp
    monkeypatch.setattr(rp, 'run', lambda *a, **k: {'ok':False,'stdout':'','stderr':''})
    result = check_playwright_runtime_identity(tmp_path)
    assert result['ok'] is False
    assert 'root_test_and_runtime_version_mismatch' in result['conflicts']


def test_runtime_identity_accepts_matching_versions(tmp_path: Path, monkeypatch):
    _write(tmp_path / 'node_modules/@playwright/test/package.json', json.dumps({'version':'1.62.0'}))
    _write(tmp_path / 'node_modules/playwright/package.json', json.dumps({'version':'1.62.0'}))
    import astra_cli.runtime_preflight as rp
    monkeypatch.setattr(rp, 'run', lambda *a, **k: {'ok':True,'stdout':json.dumps({'dependencies': {'@playwright/test': {'version':'1.62.0'}, 'playwright': {'version':'1.62.0'}}}),'stderr':''})
    result = check_playwright_runtime_identity(tmp_path)
    assert result['ok'] is True


def test_normalizes_unambiguous_generated_spec_to_canonical_source(tmp_path: Path):
    spec = tmp_path / 'tests/generated/x.spec.ts'
    _write(spec, "import { test, expect } from 'playwright/test';\ntest.describe('x',()=>{});\n")
    result = _normalize_playwright_test_identity(tmp_path, ['tests/generated/x.spec.ts'], {'fixture_import':'@playwright/test'})
    assert result['normalized_specs'] == ['tests/generated/x.spec.ts']
    assert "from '@playwright/test'" in spec.read_text(encoding='utf-8')
    assert _validate_playwright_test_identity(tmp_path, ['tests/generated/x.spec.ts'], {'fixture_import':'@playwright/test'})['ok'] is True
