from __future__ import annotations

import json
from pathlib import Path

from astra_eval.metrics import scan_code_quality, prf, golden_overlap, aggregate_score
from astra_eval import codex_judge


def test_prf_is_mathematically_correct():
    out = prf(8, 2, 4)
    assert out['precision'] == 0.8
    assert out['recall'] == 0.6667
    assert out['f1'] == 0.7273


def test_locator_quality_rewards_semantic_locators_and_penalizes_brittle_patterns(tmp_path: Path):
    good = tmp_path / 'good.spec.ts'
    good.write_text("await page.getByTestId('save').click();\nawait page.getByRole('button',{name:'Continue'}).click();", encoding='utf-8')
    bad = tmp_path / 'bad.spec.ts'
    bad.write_text("await page.locator('.css-18j1x2').nth(2).click();\nawait page.locator('//div[3]/button').click();\nawait page.waitForTimeout(5000);", encoding='utf-8')
    g = scan_code_quality([good]); b = scan_code_quality([bad])
    assert g['locator_stability_score'] > b['locator_stability_score']
    assert b['positional'] > 0 and b['xpath'] > 0 and b['hard_wait'] > 0


def test_secret_and_skip_hygiene_is_penalized(tmp_path: Path):
    spec = tmp_path / 'x.spec.ts'
    spec.write_text("test.skip(true, 'missing'); const password = 'Secret123';", encoding='utf-8')
    out = scan_code_quality([spec])
    assert out['skip_or_fixme'] == 1
    assert out['secret_literal'] == 1
    assert out['code_hygiene_score'] < 1.0


def test_golden_precision_recall_f1_is_deterministic():
    golden = {'expected_files':['a.spec.ts','Page.ts'], 'expected_methods':['login','save']}
    actual = {'actual_files':['a.spec.ts','Extra.ts'], 'actual_methods':['login']}
    out = golden_overlap(golden, actual)
    assert out['overall']['tp'] == 2
    assert out['overall']['fp'] == 1
    assert out['overall']['fn'] == 2
    assert 0 <= out['overall']['f1'] <= 1


def test_codex_judge_parses_jsonl_agent_message(monkeypatch, tmp_path: Path):
    payload = {
        'faithfulness': {'score':0.9,'reason':'grounded'}, 'correctness': {'score':0.8,'reason':'mostly correct'},
        'hallucination': {'score':0.1,'reason':'one unsupported assumption'},
        'instruction_adherence': {'score':0.95,'reason':'ok'}, 'scenario_coverage': {'score':0.75,'reason':'one missed check'},
        'framework_consistency': {'score':1.0,'reason':'ok'}, 'locator_grounding': {'score':0.9,'reason':'semantic'},
        'step_confusion': {'tp':3,'fp':1,'fn':1,'reason':'one extra and one missing'},
    }
    jsonl = json.dumps({'type':'item.completed','item':{'type':'agent_message','text':json.dumps(payload)}}) + '\n'
    monkeypatch.setattr(codex_judge, 'codex_exec', lambda *a, **k: {'ok':True,'stdout':jsonl,'elapsed_seconds':1.2})
    out = codex_judge.judge(cwd=tmp_path, feature='x', reference_text='ref', generated_text='code')
    assert out['ok'] is True
    assert out['faithfulness']['score'] == 0.9
    assert out['step_confusion']['precision'] == 0.75
    assert out['step_confusion']['recall'] == 0.75
    assert out['step_confusion']['f1'] == 0.75


def test_aggregate_inverts_hallucination_rate():
    metrics = {
        'architecture':{'score':1}, 'code_quality':{'locator_stability_score':1,'code_hygiene_score':1},
        'safety':{'score':1}, 'execution':{'status':'PASS','actually_executed':1},
    }
    good = {'faithfulness':{'score':1},'correctness':{'score':1},'hallucination':{'score':0},'step_confusion':{'f1':1}}
    bad = {'faithfulness':{'score':1},'correctness':{'score':1},'hallucination':{'score':1},'step_confusion':{'f1':1}}
    assert aggregate_score(metrics, good)['score'] > aggregate_score(metrics, bad)['score']


def test_full_evaluation_runs_without_optional_deepeval_or_ragas(tmp_path: Path, monkeypatch):
    from astra_eval import runner
    fw = tmp_path / 'fw'; (fw / 'tests/generated').mkdir(parents=True)
    spec = fw / 'tests/generated/sampletest.spec.ts'
    spec.write_text("import { test, expect } from '@playwright/test'; test('x', async({page})=>{await page.getByRole('link',{name:'Forms'}).click();});", encoding='utf-8')
    handoff = tmp_path / 'handoff.json'
    handoff.write_text(json.dumps({
        'schema':'astraheal.agent-handoff/v1','kind':'astra.codegen','feature':'sampletest','framework_path':str(fw),'payload':{
            'ok':True,'changed_files':['tests/generated/sampletest.spec.ts'],
            'runtime_execution':{'execution_status':'PASS','passed_count':1,'failed_count':0,'skipped_count':0,'elapsed_seconds':2.5},
            'architecture_validation':{'ok':True,'violations':[],'warnings':[]},
            'architecture_plan':{'framework_family':'simple_playwright','runner_mode':'playwright_test','scenarios':[{'title':'Open Forms','steps':['Click Forms']}], 'generation_naming':{'expected_spec_path':'tests/generated/sampletest.spec.ts'}},
            'performance':{'codex_elapsed_seconds':4.0,'codex_prompt_characters':1200},
        }}), encoding='utf-8')
    monkeypatch.setattr(runner, 'ROOT', tmp_path)
    report = runner.evaluate(framework=str(fw), feature='sampletest', handoff=str(handoff), judge='none', out_dir=str(tmp_path/'eval'))
    assert report['metrics']['execution']['status'] == 'PASS'
    assert report['metrics']['execution']['actually_executed'] == 1
    assert report['metrics']['code_quality']['locator_stability_score'] > 0
    assert Path(report['artifacts']['json']).exists()
    assert Path(report['artifacts']['html']).exists()
    assert Path(report['artifacts']['csv']).exists()


def test_normal_codegen_workflow_wrappers_are_unchanged_from_v149():
    here = Path(__file__).resolve().parents[1]
    old = Path('/mnt/data/codegen_eval_work/AstraHealAI_01_Codegen_Agent_v1.4.9')
    if not old.exists():
        return
    for name in ('configure.cmd','generate.cmd','rollback.cmd','configure.ps1','generate.ps1','rollback.ps1','configure.sh','generate.sh','rollback.sh'):
        assert (here/'scripts'/name).read_bytes() == (old/'scripts'/name).read_bytes()
    for name in ('setup.cmd','setup.ps1','setup.sh'):
        new = (here/'scripts'/name).read_text(encoding='utf-8').replace('v1.4.10','v1.4.9')
        old_text = (old/'scripts'/name).read_text(encoding='utf-8')
        assert new == old_text


def test_evaluation_dependencies_are_optional_not_normal_runtime():
    root = Path(__file__).resolve().parents[1]
    pyproject = (root/'pyproject.toml').read_text(encoding='utf-8')
    deps_block = pyproject.split('[project.optional-dependencies]')[0]
    assert 'deepeval' not in deps_block.lower()
    assert 'ragas' not in deps_block.lower()
    assert 'evaluation = ["deepeval>=4.1,<5", "ragas>=0.4,<1"' in pyproject


def test_evaluation_wrapper_files_exist():
    root = Path(__file__).resolve().parents[1]
    for name in ('evaluation.cmd','evaluation.ps1','evaluation.sh','setup-evaluation.cmd','setup-evaluation.ps1','setup-evaluation.sh'):
        assert (root/'scripts'/name).exists()


def test_cli_supports_optional_standards_without_changing_default():
    from astra_eval.cli import build
    parser = build()
    normal = parser.parse_args(["--framework","C:/repo","--feature","x"])
    assert normal.judge == "codex" and normal.standards == "none"
    std = parser.parse_args(["--framework","C:/repo","--feature","x","--standards","both"])
    assert std.standards == "both"


def test_optional_standard_adapters_fail_closed_when_not_configured(monkeypatch):
    from astra_eval import standard_adapters as sa
    # Ragas native metrics must never silently consume a provider unless explicitly configured.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    if sa.availability()["ragas"]["installed"]:
        out = sa.run_ragas(user_input="x", actual_output="y", expected_output="z", retrieval_context="ctx")
        assert out["ok"] is False and out["status"] == "EVALUATOR_NOT_CONFIGURED"
