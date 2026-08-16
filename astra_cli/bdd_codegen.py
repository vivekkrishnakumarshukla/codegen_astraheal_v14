from __future__ import annotations
import json, re
from pathlib import Path
from typing import Any


def _safe(s: str, fallback='feature') -> str:
    v = re.sub(r'[^a-zA-Z0-9_-]+', '-', str(s or '').strip()).strip('-').lower()
    return v or fallback

def _q(s: str) -> str:
    return json.dumps(str(s or ''), ensure_ascii=False)

def _clean_target(action: str, target: str) -> str:
    text=str(target or '').strip()
    a=str(action or '').strip().lower()
    aliases={
        'goto': ('goto','go to','navigate to','open','launch'),
        'verify': ('verify','validate','expect','assert'),
        'fill': ('fill','type','enter'),
        'click': ('click','tap','press'),
        'select': ('select','choose'),
    }
    tokens=aliases.get(a,(a,))
    for token in sorted((x for x in tokens if x), key=len, reverse=True):
        if text.lower().startswith(token+' '):
            return text[len(token):].strip() or text
    return text

def _gherkin_keyword(action: str, first: bool) -> str:
    a=(action or '').lower()
    if first: return 'Given'
    if a in {'verify','validate','expect','assert'}: return 'Then'
    return 'When' if a in {'goto','open','launch','navigate','click','fill','type','enter','select','check','press','hover'} else 'And'

def generate(framework: str, feature: str, payload: dict[str, Any], mode: str='both', approve_runtime_changes: bool=False, architecture_plan: dict[str, Any] | None=None) -> dict[str, Any]:
    root=Path(framework).expanduser().resolve(); root.mkdir(parents=True, exist_ok=True)
    name=_safe(feature)
    plan = architecture_plan or {}
    bdd_runtime = plan.get('bdd_runtime') or {}
    is_racpad = str(plan.get('framework_family') or '') == 'racpad_enterprise_playwright'
    if plan and not bdd_runtime.get('runtime_dependency_present'):
        proposal_dir = root/'.astraheal'/'proposals'
        proposal_dir.mkdir(parents=True, exist_ok=True)
        module = str(plan.get('module') or '')
        contract = plan.get('framework_contract') or {}
        flavor = str(plan.get('framework_flavor') or contract.get('architecture') or 'playwright')
        page_roots = contract.get('page_roots') or []
        existing_feature_roots = contract.get('feature_roots') or []
        existing_step_roots = contract.get('step_definition_roots') or []
        if existing_feature_roots:
            feature_layout = f"{existing_feature_roots[0].rstrip('/')}/<feature>.feature"
        elif module:
            feature_layout = f'src/test/features/{module}/<feature>.feature' if flavor in {'racpad','enterprise'} else f'features/{module}/<feature>.feature'
        else:
            feature_layout = 'features/<feature>.feature'
        if existing_step_roots:
            step_layout = f"{existing_step_roots[0].rstrip('/')}/<feature>.steps.ts"
        elif module:
            step_layout = f'src/test/step-definitions/{module}/<feature>.steps.ts' if flavor in {'racpad','enterprise'} else f'features/step-definitions/{module}/<feature>.steps.ts'
        else:
            step_layout = 'features/step-definitions/<feature>.steps.ts'
        constraints = [
            'Keep Playwright-native tests working; Cucumber enablement must be additive and independently validated.',
            'Reuse the existing environment/credential/data-loading contract rather than duplicating secrets or base URLs.',
            'Generate unique reusable step definitions and validate them with cucumber-js --dry-run.',
        ]
        if page_roots:
            constraints += [
                f"Step definitions must call reusable page/action methods from the discovered page roots: {', '.join(page_roots)}.",
                'Do not place page.locator/getByRole selectors directly in step definitions when the page/action layer owns UI behavior.',
            ]
        proposal = {
            'schema_version': 'astraheal.framework-proposal/v2',
            'kind': 'enable-cucumber-runtime',
            'framework_flavor': flavor,
            'requires_human_approval': True,
            'approval_token': 'FRAMEWORK_UPDATE_APPROVED',
            'reason': 'The target repository does not currently declare a native @cucumber/cucumber runtime. Adding a second runner changes package/config/runtime behavior and is a framework-foundation change.',
            'recommended_layout': {
                'features': feature_layout,
                'steps': step_layout,
                'world_or_hooks': 'preserve existing support convention or add the minimum approved support layer',
            },
            'constraints': constraints,
            'required_packages': ['@cucumber/cucumber', 'tsx'],
            'recommended_validation': ['npx cucumber-js --dry-run', 'npx playwright test --list when native Playwright specs remain'],
        }
        proposal_file=proposal_dir/f'{name}-cucumber-runtime.json'
        proposal_file.write_text(json.dumps(proposal,indent=2)+'\n',encoding='utf-8')
        return {
            'ok': True, 'mode': mode, 'generated': False, 'proposal_only': True,
            'proposal_file': str(proposal_file), 'runtime_proposal': proposal,
            'warning': 'BDD/Gherkin semantics are supported, but this repository does not currently contain a native Cucumber runtime. No package/config/foundation file was modified.'
        }
    features_dir = root/'features'/'generated'
    steps_dir = root/'features'/'step-definitions'/'generated'
    support_dir = root/'features'/'support'
    features_dir.mkdir(parents=True, exist_ok=True); steps_dir.mkdir(parents=True, exist_ok=True); support_dir.mkdir(parents=True, exist_ok=True)
    feature_lines=[f'Feature: {feature}', '']
    step_lines=["import { Given, When, Then } from '@cucumber/cucumber';", "import { expect } from '@playwright/test';", "import { AstraWorld } from '../../support/astra-world';", '']
    seen=set()
    for scenario in payload.get('scenarios') or []:
        title=str(scenario.get('title') or scenario.get('id') or 'Generated scenario')
        feature_lines += [f'  Scenario: {title}']
        for i, step in enumerate(scenario.get('steps') or []):
            action=str(step.get('action') or 'perform'); target=_clean_target(action,str(step.get('target') or step.get('description') or 'page'))
            value=str(step.get('value') or '')
            desc=f"{action} {target}" + (f" with {value}" if value and not step.get('value_sensitive') else '')
            kw=_gherkin_keyword(action, i==0)
            feature_lines.append(f'    {kw} {desc}')
            pattern=desc.replace('\\','\\\\').replace("'", "\\'")
            key=(kw,pattern)
            if key in seen: continue
            seen.add(key)
            fn='Given' if kw=='Given' else ('Then' if kw=='Then' else 'When')
            low=action.lower()
            body="await this.performStep("+_q(action)+", "+_q(target)+", "+_q('' if step.get('value_sensitive') else value)+");"
            if low in {'verify','validate','expect','assert'}:
                body="await this.verifyStep("+_q(target)+");"
            step_lines += [f"{fn}('{pattern}', async function (this: AstraWorld) {{", f"  {body}", "});", '']
        feature_lines.append('')
    feature_file=features_dir/f'{name}.feature'; step_file=steps_dir/f'{name}.steps.ts'
    feature_file.write_text('\n'.join(feature_lines)+'\n', encoding='utf-8')
    step_file.write_text('\n'.join(step_lines)+'\n', encoding='utf-8')
    world_file=support_dir/'astra-world.ts'
    if not world_file.exists():
        world_file.write_text("""import { World, IWorldOptions, setWorldConstructor, Before, After } from '@cucumber/cucumber';\nimport { chromium, Browser, BrowserContext, Page, expect } from '@playwright/test';\n\nexport class AstraWorld extends World {\n  browser!: Browser; context!: BrowserContext; page!: Page;\n  constructor(options: IWorldOptions) { super(options); }\n  async performStep(action: string, target: string, value = '') {\n    const low = `${action} ${target}`.toLowerCase();\n    if (['goto','open','launch','navigate'].includes(action.toLowerCase())) { await this.page.goto(value || process.env.BASE_URL || target); return; }\n    let locator = low.includes('button') || action.toLowerCase()==='click' ? this.page.getByRole('button', { name: new RegExp(target, 'i') }) : this.page.getByText(target, { exact: false });\n    if (['fill','type','enter'].includes(action.toLowerCase())) locator = this.page.getByRole('textbox', { name: new RegExp(target, 'i') });\n    if (['fill','type','enter'].includes(action.toLowerCase())) await locator.fill(value); else await locator.click();\n  }\n  async verifyStep(target: string) { await expect(this.page.getByText(target, { exact: false })).toBeVisible(); }\n}\nsetWorldConstructor(AstraWorld);\nBefore(async function(this: AstraWorld){ this.browser=await chromium.launch({headless: process.env.HEADED !== 'true'}); this.context=await this.browser.newContext(); this.page=await this.context.newPage(); });\nAfter(async function(this: AstraWorld){ await this.context?.close(); await this.browser?.close(); });\n""", encoding='utf-8')
    cucumber_cfg=root/'cucumber.mjs'
    proposal={"required_packages": ["@cucumber/cucumber", "@playwright/test", "tsx"], "config_file": str(cucumber_cfg), "package_json_changes_are_gated": True}
    changed=[]
    if approve_runtime_changes and not cucumber_cfg.exists():
        cucumber_cfg.write_text("export default { paths: ['features/**/*.feature'], import: ['features/support/**/*.ts','features/step-definitions/**/*.ts'], loader: ['tsx/esm'], format: ['progress-bar'] };\n", encoding='utf-8'); changed.append(str(cucumber_cfg))
    return {"ok": True, "mode": mode, "feature_file": str(feature_file), "step_definition_file": str(step_file), "world_file": str(world_file), "runtime_changes_applied": changed, "runtime_proposal": proposal,
            "warning": "Generated step definitions are a safe baseline. The existing framework generator/Codex review should replace generic locators with proven reusable page-object methods and Codegen/MCP evidence."}
