from pathlib import Path
import io

from openpyxl import Workbook

from qa_pipeline.agents.phase3_reuse_aware_codegen.locator_intelligence import rank_candidates
from qa_pipeline.modules.playwright_ts_generator.enterprise_add_new_tests import _parse_excel, parse_plain_testcases
from astra_cli.testcase_intelligence import extract_source_text, assess_normalization


def test_locator_intelligence_prefers_stable_semantic_contracts():
    ranked = rank_candidates([
        {'strategy': 'css', 'value': '.MuiButton-root.css-18j1x2', 'confidence': 0.99},
        {'strategy': 'css', 'value': '#btn_784839', 'confidence': 0.99},
        {'strategy': 'role', 'role': 'button', 'value': 'Sign in', 'exact': True, 'confidence': 0.97},
        {'strategy': 'testId', 'value': 'login-submit', 'confidence': 0.99},
        {'strategy': 'css', 'value': 'form > button:nth-child(2)', 'confidence': 0.99},
    ])
    assert ranked[0]['strategy'] == 'testId'
    assert ranked[1]['strategy'] == 'role'
    assert any('probable_generated_css_class' in x.get('instability_reasons', []) for x in ranked)
    positional = next(x for x in ranked if 'nth-child' in x['value'])
    assert positional['stability_score'] < ranked[0]['stability_score']


def test_plain_text_accepts_nonstandard_business_labels():
    text = '''
Case Ref: HP-42
Objective: Verify homepage navigation
Setup: User can access the QA site
Procedure: 1. Open https://example.test 2. Click Login 3. Verify Dashboard is visible
Pass Criteria: Dashboard is displayed
'''
    payload = parse_plain_testcases(text, 'homepage')
    assert payload['scenario_count'] == 1
    scenario = payload['scenarios'][0]
    assert 'homepage navigation' in scenario['title'].lower()
    assert len(scenario['steps']) >= 3
    assert 'Dashboard' in scenario['expected_result']


def test_excel_accepts_unconventional_headers_and_multiline_steps():
    wb = Workbook(); ws = wb.active
    ws.append(['Intro', 'QA functional cases', '', ''])
    ws.append(['Case Ref', 'Business Flow', 'Procedure', 'Pass Criteria'])
    ws.append(['INV-1', 'Search inventory', '1. Open inventory\n2. Enter ABC in Search\n3. Click Search', 'Inventory results are visible'])
    buf = io.BytesIO(); wb.save(buf)
    payload = _parse_excel(buf.getvalue(), 'inventory')
    assert payload['scenario_count'] == 1
    scenario = payload['scenarios'][0]
    assert scenario['id'].endswith('INV-1') or 'INV-1' in scenario['id']
    assert scenario['title'] == 'Search inventory'
    assert len(scenario['steps']) >= 3
    assert scenario['expected_result'] == 'Inventory results are visible'


def test_vertical_excel_style_falls_back_to_schema_free_plain_parser():
    wb = Workbook(); ws = wb.active
    ws.append(['Case Ref', 'AUTH-7'])
    ws.append(['Objective', 'Valid user can sign in'])
    ws.append(['Procedure', '1. Open login page\n2. Enter username\n3. Enter password\n4. Click Sign in'])
    ws.append(['Success Criteria', 'Home page loads successfully'])
    buf = io.BytesIO(); wb.save(buf)
    payload = _parse_excel(buf.getvalue(), 'login')
    assert payload['scenario_count'] == 1
    scenario = payload['scenarios'][0]
    assert 'sign in' in scenario['title'].lower()
    assert len(scenario['steps']) >= 4


def test_pdf_text_extraction_and_normalization_quality(tmp_path: Path):
    # The extraction helper supports PDFs, while this test uses Markdown to verify
    # the common source-intelligence quality contract without a PDF writer dependency.
    source = tmp_path / 'case.md'
    source.write_text('''# Login\nCase Ref: L1\nObjective: Login\nSteps:\n1. Open app\n2. Click Login\nExpected: Home is visible\n''', encoding='utf-8')
    text, meta = extract_source_text(source)
    payload = parse_plain_testcases(text, 'login')
    quality = assess_normalization(payload, text)
    assert meta['suffix'] == '.md'
    assert quality['score'] >= 0.62
    assert quality['low_confidence'] is False


def test_live_locator_approval_requires_unique_visible_actionable_target():
    from qa_pipeline.agentic.functional_walkthrough import _verified_locator_for_element

    class FakeLocator:
        def __init__(self, marker='el-1', count=1, visible=True, enabled=True):
            self.marker = marker; self._count = count; self._visible = visible; self._enabled = enabled
        def count(self): return self._count
        def evaluate_all(self, _script): return [self.marker] * self._count
        def is_visible(self): return self._visible
        def is_enabled(self): return self._enabled

    class FakePage:
        def get_by_test_id(self, value): return FakeLocator('el-1' if value == 'login-submit' else 'other')
        def get_by_role(self, role, name, exact=False): return FakeLocator('el-1')
        def get_by_label(self, value, exact=False): return FakeLocator('el-1', enabled=False)
        def get_by_placeholder(self, value, exact=False): return FakeLocator('el-1')
        def get_by_alt_text(self, value, exact=False): return FakeLocator('el-1')
        def get_by_title(self, value, exact=False): return FakeLocator('el-1')
        def get_by_text(self, value, exact=False): return FakeLocator('el-1')
        def locator(self, value): return FakeLocator('el-1')

    bundle = {
        'all_candidates': [
            {'strategy':'label', 'value':'Sign in', 'confidence':0.99},
            {'strategy':'role', 'role':'button', 'value':'Sign in', 'exact':True, 'confidence':0.97},
            {'strategy':'testId', 'value':'login-submit', 'confidence':0.99},
        ]
    }
    result = _verified_locator_for_element(FakePage(), bundle, 'el-1', action='click')
    assert result['ok'] is True
    assert result['strategy'] == 'testId'
    assert result['approval']['uniqueness_verified'] is True
    assert result['stability_score'] >= 100


def test_codex_semantic_fallback_redacts_secret_like_source(tmp_path: Path, monkeypatch):
    from astra_cli import testcase_intelligence
    source = tmp_path / 'odd-layout.txt'
    source.write_text('Business journey login. Password: TopSecret123! Then click Sign in.', encoding='utf-8')
    captured = {}
    monkeypatch.setattr(testcase_intelligence, 'which', lambda name: 'codex' if name == 'codex' else '')
    def fake_run(cmd, *, cwd=None, input_text='', timeout=0, **kwargs):
        captured['prompt'] = input_text
        return {
            'ok': True, 'returncode': 0, 'stderr': '',
            'stdout': '{"scenarios":[{"id":"A1","title":"Login","steps":[{"step_number":"1","description":"Open login page"},{"step_number":"2","description":"Enter password"},{"step_number":"3","description":"Click Sign in"}],"expected_result":"Home page is visible"}]}'
        }
    monkeypatch.setattr(testcase_intelligence, 'run', fake_run)
    result = testcase_intelligence.normalize_with_codex(source, 'login')
    assert result['ok'] is True
    assert 'TopSecret123!' not in captured['prompt']
    assert '[REDACTED_RUNTIME_SECRET]' in captured['prompt']
    assert result['payload']['scenario_count'] == 1
    password_step = next(s for s in result['payload']['scenarios'][0]['steps'] if 'password' in s['target'].lower())
    assert password_step.get('value_sensitive') is True
    assert 'value' not in password_step


def test_semicolon_csv_is_schema_free_and_routes_through_excel_parser(tmp_path: Path):
    from astra_cli.source_adapter import adapt
    source = tmp_path / 'cases.csv'
    source.write_text('Case Ref;Business Flow;Procedure;Pass Criteria\nC-1;Open forms;1. Open home page 2. Click Forms;Forms page is visible\n', encoding='utf-8')
    data, name, meta = adapt(str(source))
    assert name.endswith('.xlsx')
    assert meta['delimiter'] == ';'
    payload = _parse_excel(data, 'forms')
    assert payload['scenario_count'] == 1
    assert payload['scenarios'][0]['title'] == 'Open forms'
    assert len(payload['scenarios'][0]['steps']) >= 2


def test_excel_can_find_testcases_on_later_sheet_with_intro_sheet():
    wb = Workbook()
    intro = wb.active
    intro.title = 'Instructions'
    intro.append(['Functional Test Pack'])
    intro.append(['Owner', 'QA Team'])
    cases = wb.create_sheet('Inventory Cases')
    cases.append(['Identifier', 'Purpose', 'Workflow', 'Acceptance Criteria'])
    cases.append(['INV-77', 'Open search', '1. Open inventory\n2. Click Search', 'Search panel is visible'])
    buf = io.BytesIO(); wb.save(buf)
    payload = _parse_excel(buf.getvalue(), 'inventory')
    assert payload['scenario_count'] >= 1
    match = next(s for s in payload['scenarios'] if 'Open search' in s.get('title', ''))
    assert len(match['steps']) >= 2


def test_image_only_pdf_safe_stops_with_ocr_guidance(tmp_path: Path):
    from pypdf import PdfWriter
    source = tmp_path / 'scan.pdf'
    writer = PdfWriter(); writer.add_blank_page(width=300, height=300)
    with source.open('wb') as fh:
        writer.write(fh)
    text, meta = extract_source_text(source)
    assert text.strip() == ''
    assert 'OCR' in meta.get('warning', '')
