from __future__ import annotations
import argparse, json, os, re
from pathlib import Path
from .common import emit, doctor, configure_codex_mcp, codex_exec, ARTIFACTS, read_json, write_json, which
from .contracts import handoff
from .source_adapter import adapt
from .framework_architecture import analyze_framework, build_generation_plan, standards_advice, architecture_prompt, validate_changed_paths, load_rules
from .runtime_preflight import check_framework_runtime, install_framework_browsers
from .runtime_profile import configure_profile, runtime_context
from .progress import progress

ROLE='codegen'
import os; os.environ.setdefault('ASTRAHEAL_CODEX_SANDBOX','workspace-write')


def _is_gherkin_source(args) -> bool:
    suffix = Path(str(getattr(args, 'source', '') or '')).suffix.lower()
    return suffix == '.feature' or str(getattr(args, 'source_mode', '') or '').lower() in {'bdd', 'gherkin', 'cucumber'}


def _effective_output_mode(args, profile: dict) -> str:
    explicit = str(getattr(args, 'bdd_output', 'auto') or 'auto')
    if explicit != 'auto':
        return explicit
    runner = str(profile.get('runner_mode') or 'playwright_test')
    gherkin = _is_gherkin_source(args)
    if runner == 'cucumber_js':
        return 'cucumber'
    if runner == 'hybrid':
        return 'cucumber' if gherkin else 'playwright'
    # Gherkin can still be normalized into native Playwright specs when the target
    # repo has no Cucumber runtime. Auto mode does not silently migrate frameworks.
    return 'playwright'


def _codex_safe_payload(value, ctx: dict):
    """Remove runtime secrets before any testcase/grounding structure reaches Codex."""
    env = dict(ctx.get('execution_env') or {})
    replacements = {
        str(env.get('ASTRAHEAL_APP_PASSWORD') or ''): '${ASTRAHEAL_APP_PASSWORD}',
        str(env.get('ASTRAHEAL_APP_USERNAME') or ''): '${ASTRAHEAL_APP_USERNAME}',
    }
    replacements = {k: v for k, v in replacements.items() if k}
    secret_key = re.compile(r'(password|passcode|secret|token|api[_-]?key|pin)', re.I)

    def clean(item, key=''):
        if isinstance(item, dict):
            out = {}
            for k, v in item.items():
                if secret_key.search(str(k)) and isinstance(v, (str, int, float)):
                    out[k] = '[REDACTED_RUNTIME_SECRET]'
                else:
                    out[k] = clean(v, str(k))
            return out
        if isinstance(item, list):
            return [clean(x, key) for x in item]
        if isinstance(item, str):
            text = item
            for raw, placeholder in replacements.items():
                text = text.replace(raw, placeholder)
            return text
        return item
    return clean(value)


def _safe_runtime_summary(ctx: dict) -> dict:
    auth = dict(ctx.get('auth') or {})
    return {
        'framework': ctx.get('framework') or '',
        'base_url': ctx.get('base_url') or '',
        'routes': ctx.get('routes') or {},
        'profile_file': ctx.get('profile_file') or '',
        'browser': ctx.get('browser') or {},
        'auth': {
            'username_present': bool(auth.get('username_present')),
            'password_available_locally': bool(auth.get('password_available')),
            'storage_state_configured': bool(auth.get('storage_state')),
            'storage_state_file': str(auth.get('storage_state') or ''),
        },
    }


def _seed_runtime_credentials(feature: str, normalized: dict, ctx: dict) -> None:
    auth = dict(ctx.get('auth') or {})
    if not (auth.get('username_present') and auth.get('password_available')):
        return
    env = dict(ctx.get('execution_env') or {})
    username = str(env.get('ASTRAHEAL_APP_USERNAME') or '')
    password = str(env.get('ASTRAHEAL_APP_PASSWORD') or '')
    if not username and not password:
        return
    from qa_pipeline.agentic.credential_vault import store_feature_credential_profiles
    profiles = {}
    for idx, scenario in enumerate((normalized.get('scenarios') or []) if isinstance(normalized, dict) else [], 1):
        sid = str(scenario.get('id') or f'SCENARIO-{idx}')
        profiles[sid] = {'username': username, 'password': password, 'role': 'default', 'profile_id': sid}
    if profiles:
        store_feature_credential_profiles(feature, profiles, ttl_seconds=3600)


def _grounding_summary(result: dict) -> dict:
    walkthrough = dict(result.get('walkthrough') or {})
    scenarios = []
    for scenario in walkthrough.get('scenarios') or []:
        steps = []
        for step in scenario.get('steps') or []:
            locator = dict(step.get('locator') or {})
            steps.append({
                'step_index': step.get('step_index'),
                'action': step.get('action'),
                'target': step.get('original_step') or step.get('enhanced_step') or '',
                'ok': bool(step.get('ok')),
                'page_url_after': step.get('page_url_after') or '',
                'locator': {k: locator.get(k) for k in ('strategy','value','role','playwright_expression','confidence','stability_score','stability_kind','approval') if locator.get(k) not in (None, '')},
            })
        scenarios.append({'scenario_id': scenario.get('scenario_id'), 'status': scenario.get('status'), 'steps': steps})
    return {
        'attempted': bool(result.get('attempted')),
        'ok': bool(result.get('ok')),
        'partial': bool(result.get('partial')),
        'storage_state_used': bool(result.get('storage_state_used')),
        'verified_locator_count': int(walkthrough.get('verified_locator_count') or 0),
        'scenarios': scenarios,
    }


def cmd_configure(args):
    # Save non-secret runtime metadata first. Dependency bootstrap is a deliberate
    # part of this common configure command and happens before optional auth capture.
    saved = configure_profile(
        args.framework, base_url=args.base_url, routes=args.route, username=args.username,
        store_password=args.store_password, capture_auth=False, profile_name=args.profile,
        browser_strategy=args.browser_strategy, cdp_endpoint=args.cdp_endpoint,
    )
    if not saved.get('ok'):
        return emit(saved, args.out)
    profile = analyze_framework(args.framework, feature=args.feature, persist=True)
    if not profile.get('ok'):
        return emit(profile, args.out)
    preflight = check_framework_runtime(args.framework, runner_mode=str(profile.get('runner_mode') or 'playwright_test'), auto_bootstrap=True, refresh_cache=True)
    browser_runtime = install_framework_browsers(args.framework) if preflight.get('ok') else {'ok': False, 'skipped': True, 'reason': 'runtime_preflight_failed'}
    mcp = configure_codex_mcp(headless=(args.browser_strategy == 'standard'), force_reconfigure=(args.browser_strategy != 'standard'))
    auth_capture = {'ok': True, 'skipped': True}
    if args.capture_auth:
        if not preflight.get('ok'):
            return emit({'ok': False, 'profile': saved, 'framework_profile': profile, 'runtime_preflight': preflight, 'mcp': mcp,
                         'message': 'Target runtime must be ready before authentication capture.'}, args.out)
        captured = configure_profile(
            args.framework, base_url=args.base_url, routes=[], username=args.username,
            store_password=False, capture_auth=True, profile_name=args.profile,
            browser_strategy=args.browser_strategy, cdp_endpoint=args.cdp_endpoint,
        )
        auth_capture = captured.get('auth_capture') or captured
    ctx = runtime_context(args.framework, base_url_override=args.base_url)
    result = {
        'ok': bool(preflight.get('ok')) and bool(browser_runtime.get('ok')) and bool(mcp.get('ok')) and bool(auth_capture.get('ok', True)),
        'framework_family': profile.get('family'),
        'framework_flavor': profile.get('flavor'),
        'runner_mode': profile.get('runner_mode'),
        'runtime_profile': _safe_runtime_summary(ctx),
        'runtime_preflight': preflight,
        'target_browser_runtime': browser_runtime,
        'playwright_mcp': mcp,
        'auth_capture': auth_capture,
        'message': 'Common Codegen configuration completed. The same configure command is used for simple, POM, enterprise, RACPAD, Cucumber and hybrid frameworks.',
    }
    from .console_output import emit_configuration_result
    return emit_configuration_result(result, args.out)

def _load(args):
    progress("Intake", f"Reading and normalizing testcase input: {Path(str(args.source)).name}", 5, force=True)
    from qa_pipeline.modules.playwright_ts_generator.controller import load_functional_testcases_enterprise
    from qa_pipeline.modules.playwright_ts_generator.enterprise_add_new_tests import save_normalized_source
    from .testcase_intelligence import extract_source_text, assess_normalization, normalize_with_codex

    data, name, meta = adapt(args.source)
    result = load_functional_testcases_enterprise(feature=args.feature, uploaded_bytes=data, uploaded_name=name, source_mode=args.source_mode)
    try:
        source_text, extraction_meta = extract_source_text(args.source)
    except Exception as exc:
        source_text, extraction_meta = '', {'path': str(args.source), 'error': f'{type(exc).__name__}: {exc}'}
    payload = _normalized_payload(result) if isinstance(result, dict) and result.get('ok') else {}
    quality = assess_normalization(payload if isinstance(payload, dict) else {}, source_text)
    intake = {
        'mode': 'deterministic',
        'quality': quality,
        'source_extraction': extraction_meta,
        'semantic_fallback_attempted': False,
    }

    # Arbitrary layouts are first handled deterministically. Codex is only used
    # as a semantic document-layout fallback when that result is absent or weak.
    if not result.get('ok') or quality.get('low_confidence'):
        progress("Intake", "Deterministic intake needs semantic help; using Codex CLI only for document normalization", 10, force=True)
        ai = normalize_with_codex(args.source, args.feature, source_mode=args.source_mode)
        intake['semantic_fallback_attempted'] = True
        intake['semantic_fallback'] = {k: v for k, v in ai.items() if k != 'payload'}
        if ai.get('ok') and isinstance(ai.get('payload'), dict):
            result = save_normalized_source(ai['payload'])
            result['normalization_engine'] = 'codex_semantic_fallback'
            intake['mode'] = 'codex_semantic_fallback'
            intake['quality'] = ai.get('quality') or assess_normalization(ai['payload'], source_text)

    if isinstance(result, dict):
        result['source_adapter'] = meta
        result['source_intelligence'] = intake
    progress("Intake", "Testcase normalization ready", 15, force=True)
    return result

def cmd_normalize(args): return emit(_load(args), args.out)

def cmd_analyze(args):
    from qa_pipeline.agents.existing_framework_control.controller import analyze_existing_framework
    return emit(analyze_existing_framework(args.framework, provider=args.provider, model=args.model, base_url=args.base_url), args.out)

def _normalized_payload(loaded: dict):
    payload = loaded.get('testcases') if isinstance(loaded, dict) else None
    return payload if isinstance(payload, dict) else loaded

def cmd_framework_profile(args):
    result = analyze_framework(args.framework, module_hint=args.module_name, feature=args.feature, persist=True)
    return emit(result, args.out)

def cmd_standards_check(args):
    profile = analyze_framework(args.framework, module_hint=args.module_name, feature=args.feature, persist=True)
    result = {
        'ok': bool(profile.get('ok')),
        'framework_family': profile.get('family'),
        'module': profile.get('module'),
        'standards_advice': profile.get('standards_advice') or standards_advice(profile),
        'profile_artifact': profile.get('profile_artifact', ''),
        'message': 'No framework foundation file was modified. Recommendations require explicit human approval.',
    }
    return emit(result, args.out)


def cmd_runtime_check(args):
    profile = analyze_framework(args.framework, module_hint=args.module_name, feature=args.feature, persist=True)
    if not profile.get('ok'):
        return emit(profile, args.out)
    runner = args.runner
    if runner == 'auto':
        if args.output_mode == 'playwright':
            runner = 'playwright_test'
        elif args.output_mode == 'cucumber':
            runner = 'cucumber_js'
        elif args.output_mode == 'both':
            runner = 'hybrid'
        else:
            runner = str(profile.get('runner_mode') or 'playwright_test')
    result = check_framework_runtime(args.framework, runner_mode=runner, auto_bootstrap=args.bootstrap)
    result['framework_family'] = profile.get('family')
    result['framework_flavor'] = profile.get('flavor')
    result['detected_runner_mode'] = profile.get('runner_mode')
    result['requested_runner_mode'] = runner
    return emit(result, args.out)

def cmd_rules(args):
    profiles = sorted((load_rules().get('profiles') or {}).keys())
    return emit({'ok': True, 'rule_files': {
        'stable_workflow': 'rules/stable-workflow.yaml',
        'core': 'rules/playwright-core.yaml',
        'framework_profiles': [f'rules/profiles/{name}.yaml' for name in profiles],
        'human_change_policy': 'rules/human-change-policy.yaml',
        'codex_instruction_layer': 'AGENTS.md',
        'python_enforcement': ['astra_cli/framework_architecture.py', 'astra_cli/runtime_preflight.py', 'astra_cli/architecture_codegen.py', 'astra_cli/testcase_intelligence.py', 'qa_pipeline/agents/phase3_reuse_aware_codegen/locator_intelligence.py'],
    }, 'rules': load_rules()}, args.out)


def cmd_plan_generation(args):
    loaded = _load(args)
    if not loaded.get('ok'):
        return emit(loaded, args.out)
    payload = _normalized_payload(loaded)
    scenarios = payload.get('scenarios') or [] if isinstance(payload, dict) else []
    result = build_generation_plan(args.framework, args.feature, scenarios, module_hint=args.module_name, spec_name=getattr(args, 'spec_name', '') or args.feature)
    result['source_adapter'] = loaded.get('source_adapter')
    return emit(result, args.out)

def cmd_generate(args):
    loaded = _load(args)
    if not loaded.get('ok'):
        return emit(loaded, args.out)
    normalized = _normalized_payload(loaded)
    progress("Framework", "Analyzing framework architecture and reuse contracts", 18, force=True)
    architecture_profile: dict = {}
    architecture_plan: dict = {}
    runtime_preflight: dict = {}
    previous_plan_env = os.getenv('ASTRAHEAL_ARCHITECTURE_PLAN')
    effective_test_folder = args.target_test_folder

    # Backward compatibility: generate can still accept runtime overrides.
    # Official normal workflow is setup -> configure -> generate; configure is
    # the canonical place to persist base URL, routes and authentication state.
    if args.framework and (getattr(args, 'route', None) or getattr(args, 'username', '') or getattr(args, 'store_password', False) or getattr(args, 'capture_auth', False)):
        saved_runtime = configure_profile(
            args.framework,
            base_url=args.base_url,
            routes=getattr(args, 'route', None) or [],
            username=getattr(args, 'username', ''),
            store_password=bool(getattr(args, 'store_password', False)),
            capture_auth=False,
            profile_name='default',
        )
        if not saved_runtime.get('ok'):
            return emit(saved_runtime, args.out)

    runtime_ctx: dict = runtime_context(args.framework, base_url_override=args.base_url) if args.framework else {'ok': True, 'base_url': args.base_url, 'execution_env': {}, 'codex_env': {}, 'routes': {}, 'auth': {}}
    if runtime_ctx.get('ok') is False:
        return emit(runtime_ctx, args.out)
    effective_base_url = str(runtime_ctx.get('base_url') or args.base_url or '')
    if isinstance(normalized, dict) and args.framework:
        _seed_runtime_credentials(args.feature, normalized, runtime_ctx)

    if args.framework and args.architecture_mode != 'off':
        module_hint = args.module_name or args.feature
        architecture_profile = analyze_framework(args.framework, module_hint=module_hint, feature=args.feature, persist=True)
        if not architecture_profile.get('ok'):
            return emit(architecture_profile, args.out)
        contract = architecture_profile.get('framework_contract') or {}
        if args.architecture_mode == 'strict' and contract.get('module_required') and not architecture_profile.get('module'):
            return emit({
                'ok': False,
                'needs_user_input': True,
                'message': 'The discovered framework is module-partitioned and module resolution is ambiguous. Pass --module-name using an existing module/spec child folder.',
                'framework_family': architecture_profile.get('family'),
                'candidates': (architecture_profile.get('module_resolution') or {}).get('candidates', []),
            }, args.out)
        scenarios = (normalized.get('scenarios') or []) if isinstance(normalized, dict) else []
        architecture_plan = build_generation_plan(args.framework, args.feature, scenarios, module_hint=module_hint, spec_name=getattr(args, 'spec_name', '') or args.feature)
        if not architecture_plan.get('ok'):
            return emit(architecture_plan, args.out)
        codex_primary_candidate = bool(
            which('codex') and args.generation_engine in {'auto', 'architecture-codex'}
        )
        progress(
            "Framework",
            f"Detected {architecture_profile.get('family') or architecture_profile.get('flavor') or 'Playwright'}; reuse plan ready",
            24, force=True,
        )

        # Check/install the target framework's declared Node dependencies BEFORE
        # any browser grounding. This prevents the old behavior where a browser
        # opened first and generation later discovered that Playwright/TypeScript
        # was not installed. Dependency installation does not edit package.json.
        if not args.no_validate:
            preflight_runner = str(architecture_profile.get('runner_mode') or 'playwright_test')
            progress("Runtime", "Checking target dependencies and Playwright runtime readiness", 27, force=True)
            runtime_preflight = check_framework_runtime(
                Path(args.framework).expanduser().resolve(),
                runner_mode=preflight_runner,
                auto_bootstrap=True,
            )
            if not runtime_preflight.get('ok'):
                return emit({
                    'ok': False,
                    'safe_stop': True,
                    'reason': 'target_runtime_not_ready',
                    'runtime_preflight': runtime_preflight,
                    'architecture_profile': architecture_profile,
                    'architecture_plan': architecture_plan,
                    'message': runtime_preflight.get('message'),
                }, args.out)

            # Install the browser revision required by the target Node Playwright
            # runtime. This is headless setup and never opens an application window.
            if preflight_runner in {'playwright_test', 'cucumber_js', 'hybrid'}:
                target_browser_setup = install_framework_browsers(args.framework, browsers=[args.browser])
                if not target_browser_setup.get('ok'):
                    return emit({
                        'ok': False,
                        'safe_stop': True,
                        'reason': 'target_browser_runtime_not_ready',
                        'runtime_preflight': runtime_preflight,
                        'target_browser_setup': target_browser_setup,
                        'message': target_browser_setup.get('message'),
                    }, args.out)

        # A visible browser is allowed only when the user explicitly asks to
        # capture authenticated state. After capture, generation continues
        # autonomously in headless mode.
        if bool(getattr(args, 'capture_auth', False)):
            captured = configure_profile(
                args.framework,
                base_url=effective_base_url,
                routes=[],
                username=getattr(args, 'username', ''),
                store_password=False,
                capture_auth=True,
                profile_name='default',
            )
            if not captured.get('ok'):
                return emit(captured, args.out)
            runtime_ctx = runtime_context(args.framework, base_url_override=args.base_url)
            if runtime_ctx.get('ok') is False:
                return emit(runtime_ctx, args.out)
            effective_base_url = str(runtime_ctx.get('base_url') or args.base_url or '')

        architecture_plan['runtime'] = {
            'base_url': effective_base_url,
            'routes': runtime_ctx.get('routes') or {},
            'storage_state_configured': bool((runtime_ctx.get('auth') or {}).get('storage_state')),
            'raw_credentials_in_prompt': False,
            'browser': runtime_ctx.get('browser') or {},
        }
        # Performance rule: normal architecture-Codex generation gets ONE browser-intelligence
        # pass. Codex uses Playwright MCP on demand only for unresolved interactions. Running
        # AstraHeal's full walkthrough first and then MCP again duplicated browser work and was
        # the largest avoidable source of generation latency. Explicit walkthrough flags retain
        # the legacy evidence path for diagnostics.
        browser_enabled = bool(effective_base_url and not args.no_browser_grounding)
        explicit_walkthrough = bool(args.walkthrough_evidence or args.require_walkthrough or getattr(args, 'show_browser', False))
        if browser_enabled and codex_primary_candidate and not explicit_walkthrough:
            architecture_plan['browser_grounding_policy'] = {
                'enabled': True,
                'mode': 'codex_mcp_on_demand',
                'pre_walkthrough_skipped': True,
                'reason': 'single_browser_intelligence_pass_for_lower_latency',
            }
            progress("Grounding", "Playwright MCP will ground only missing interactions inside the Codex generation session", 35, force=True)
        elif browser_enabled:
            progress("Grounding", "Running explicit browser walkthrough evidence", 32, force=True)
            from qa_pipeline.agentic.browser_grounded_generation import ground_testcases_for_generation
            grounding = ground_testcases_for_generation(
                framework_path=args.framework, feature=args.feature, provider='codex', model=args.model,
                base_url=effective_base_url, browser_name=args.browser,
                headed=bool(getattr(args, 'show_browser', False)),
                allow_mutating_actions=None,
                manual_takeover_seconds=0 if not bool(getattr(args, 'show_browser', False)) else 120,
                action_timeout_seconds=20,
                storage_state=str((runtime_ctx.get('auth') or {}).get('storage_state') or ''),
            )
            architecture_plan['browser_grounding_policy'] = {'enabled': True, 'mode': 'explicit_walkthrough'}
            architecture_plan['browser_grounding_evidence'] = _codex_safe_payload(_grounding_summary(grounding), runtime_ctx)
        else:
            architecture_plan['browser_grounding_policy'] = {'enabled': False, 'mode': 'disabled'}

        native_cucumber = bool((architecture_profile.get('cucumber') or {}).get('runtime_dependency_present'))
        requested_output = _effective_output_mode(args, architecture_profile)
        args.bdd_output = requested_output
        # Enabling Cucumber in a repository that does not already have it is a framework
        # migration, not a testcase-scoped code-generation action. For `both`, generate the
        # native Playwright side and emit a Cucumber proposal. For cucumber-only, proposal-only.
        effective_output = requested_output
        if requested_output in {'cucumber', 'both'} and not native_cucumber:
            effective_output = 'playwright' if requested_output == 'both' else 'proposal_only'

        architecture_plan['requested_output_mode'] = effective_output
        architecture_plan['user_requested_output_mode'] = requested_output
        architecture_plan['source_mode'] = args.source_mode
        if architecture_plan.get('plan_artifact'):
            write_json(architecture_plan['plan_artifact'], architecture_plan)
            os.environ['ASTRAHEAL_ARCHITECTURE_PLAN'] = str(architecture_plan['plan_artifact'])
        spec_directory = str(architecture_plan.get('spec_directory') or '')
        if not effective_test_folder and spec_directory and '<module>' not in spec_directory:
            effective_test_folder = spec_directory

        if effective_output == 'proposal_only':
            from .bdd_codegen import generate as generate_bdd
            bdd = generate_bdd(
                args.framework,
                args.feature,
                normalized if isinstance(normalized, dict) else {},
                requested_output,
                False,
                architecture_plan=architecture_plan,
            )
            result = {
                'ok': True,
                'safe_stop': True,
                'generation_engine_selected': 'proposal_only',
                'architecture_profile': architecture_profile,
                'architecture_plan': architecture_plan,
                'bdd': bdd,
                'message': 'Native Cucumber output was requested, but the target repository has no Cucumber runtime. AstraHeal created a human-review proposal and did not modify framework foundation files.',
            }
            out = args.out or str(ARTIFACTS / 'handoffs' / f'{args.feature}-generation-handoff.json')
            return emit(handoff('astra.codegen', result, feature=args.feature, framework_path=str(Path(args.framework).expanduser().resolve())), out)

    try:
        codex_available = bool(which('codex'))
        if args.generation_engine == 'architecture-codex' and not codex_available:
            return emit({
                'ok': False, 'safe_stop': True, 'reason': 'codex_cli_unavailable',
                'message': 'Architecture-Codex generation was requested, but Codex CLI is not available on PATH. No framework files were modified.',
            }, args.out)

        use_architecture_codex = bool(
            args.framework and architecture_plan and (
                args.generation_engine == 'architecture-codex'
                or (args.generation_engine == 'auto' and codex_available)
            )
        )

        contract = architecture_plan.get('framework_contract') or {}
        flavor = str(architecture_plan.get('framework_flavor') or contract.get('architecture') or 'simple')
        runner = str(architecture_plan.get('runner_mode') or contract.get('runner_mode') or 'playwright_test')
        complex_architecture = bool(
            flavor != 'simple'
            or runner != 'playwright_test'
            or architecture_plan.get('contains_multi_page_flow')
            or contract.get('locator_ownership') == 'locator_repository'
        )
        if args.framework and complex_architecture and not use_architecture_codex:
            return emit({
                'ok': False,
                'safe_stop': True,
                'reason': 'complex_framework_requires_architecture_codex',
                'framework_flavor': flavor,
                'runner_mode': runner,
                'message': (
                    'A complex/adaptive Playwright framework was detected. The compatibility generator is intentionally blocked because it can flatten page/locator/fixture/BDD architecture. '
                    'Install/authenticate Codex CLI or explicitly target a genuinely simple Playwright framework.'
                ),
                'architecture_plan': architecture_plan,
                'framework_standards_advice': architecture_profile.get('standards_advice') or {},
            }, args.out)

        if use_architecture_codex:
            progress("Generation", "Starting compact architecture-aware generation with Codex CLI", 40, force=True)
            from .architecture_codegen import generate_with_codex
            allow_foundation = str(args.approve_framework_updates or '') == 'FRAMEWORK_UPDATE_APPROVED'
            codex_safe_normalized = _codex_safe_payload(normalized if isinstance(normalized, dict) else {}, runtime_ctx)
            result = generate_with_codex(
                args.framework,
                architecture_plan,
                codex_safe_normalized,
                allow_foundation_changes=allow_foundation,
                validate=not args.no_validate,
                runtime_env=dict(runtime_ctx.get('execution_env') or {}),
                codex_env=dict(runtime_ctx.get('codex_env') or {}),
                require_execution=True,
                max_repair_attempts=1,
                model=args.model,
            )
        else:
            from qa_pipeline.modules.playwright_ts_generator.controller import (
                generate_existing_framework_extension_enterprise,
                generate_new_playwright_framework,
            )
            if args.framework:
                result = generate_existing_framework_extension_enterprise(
                    framework_path=args.framework,
                    feature=args.feature,
                    provider=args.provider,
                    model=args.model,
                    base_url=effective_base_url,
                    target_test_folder=effective_test_folder,
                    target_page_file=args.target_page_file,
                    target_locator_file=args.target_locator_file,
                    placement_mode=args.placement_mode,
                    allow_new_support_files=not args.no_new_support_files,
                    validate_generated=not args.no_validate,
                    bdd_output_mode='playwright_specs',
                    use_walkthrough_evidence=args.walkthrough_evidence,
                    require_walkthrough_evidence=args.require_walkthrough,
                    execute_generated_after_creation=True,
                    browser_grounded_generation=not args.no_browser_grounding,
                    grounding_headed=not args.grounding_headless,
                    grounding_browser_name=args.browser,
                    allow_grounding_mutations=not args.grounding_read_only,
                    use_codegen_capture=not args.no_codegen_capture,
                )
            else:
                result = generate_new_playwright_framework(
                    args.feature, provider=args.provider, model=args.model, base_url=args.base_url
                )

        if isinstance(result, dict):
            result['generation_engine_selected'] = 'architecture-codex' if use_architecture_codex else 'compatibility'
            result['architecture_profile'] = architecture_profile
            result['architecture_plan'] = architecture_plan
            result['runtime_preflight'] = runtime_preflight
            result['runtime_profile'] = _safe_runtime_summary(runtime_ctx)
            if args.framework and architecture_plan:
                if 'architecture_validation' not in result:
                    changed = result.get('changed_files') or result.get('source_files') or []
                    result['architecture_validation'] = validate_changed_paths(
                        args.framework,
                        changed,
                        str(architecture_plan.get('module') or ''),
                        str(architecture_plan.get('framework_family') or ''),
                        framework_contract=architecture_plan.get('framework_contract') or {},
                    )
                result['framework_standards_advice'] = architecture_profile.get('standards_advice') or {}

        native_cucumber = bool((architecture_profile.get('cucumber') or {}).get('runtime_dependency_present')) if architecture_profile else False
        if args.framework and args.bdd_output in {'cucumber', 'both'} and isinstance(normalized, dict):
            # Architecture-Codex owns native Cucumber generation because it can preserve the
            # repository's real World/hooks/step/page contracts. The local generator is used
            # only for proposal generation when the runtime is absent.
            if not native_cucumber:
                from .bdd_codegen import generate as generate_bdd
                result['bdd'] = generate_bdd(
                    args.framework,
                    args.feature,
                    normalized,
                    args.bdd_output,
                    False,
                    architecture_plan=architecture_plan,
                )
            elif use_architecture_codex:
                result['bdd'] = {
                    'ok': bool(result.get('ok')),
                    'native_runtime': True,
                    'generated_by': 'architecture_codex',
                    'message': 'Native Cucumber artifacts were generated/validated by Codex using the discovered framework contract.',
                }

        if args.codex_review and args.framework and not use_architecture_codex:
            allow_foundation = str(args.approve_framework_updates or '') == 'FRAMEWORK_UPDATE_APPROVED'
            if architecture_plan:
                prompt = architecture_prompt(
                    architecture_plan,
                    _codex_safe_payload(normalized if isinstance(normalized, dict) else {}, runtime_ctx),
                    allow_foundation_changes=allow_foundation,
                )
            else:
                prompt = (
                    f"You are the AstraHeal Code Generation Agent. Review only the just-generated Playwright TypeScript code under {Path(args.framework).resolve()}.\n"
                    "Preserve the discovered framework architecture, reuse existing code, never invent credentials, avoid hard waits, and fix generation-related compile/discovery issues only."
                )
            result['codex_review'] = codex_exec(prompt, cwd=args.framework, sandbox='workspace-write')

        out = args.out or str(ARTIFACTS / 'handoffs' / f'{args.feature}-generation-handoff.json')
        final_handoff = handoff(
            'astra.codegen',
            result,
            feature=args.feature,
            framework_path=str(Path(args.framework).expanduser().resolve()) if args.framework else '',
        )
        from .console_output import emit_generation_handoff
        return emit_generation_handoff(final_handoff, out, args.feature)
    finally:
        if previous_plan_env is None:
            os.environ.pop('ASTRAHEAL_ARCHITECTURE_PLAN', None)
        else:
            os.environ['ASTRAHEAL_ARCHITECTURE_PLAN'] = previous_plan_env


def cmd_codegen_start(args):
    from qa_pipeline.modules.playwright_ts_generator.codegen_capture import start_codegen_capture
    return emit(start_codegen_capture(framework_path=args.framework,feature=args.feature,base_url=args.base_url,scenario_id=args.scenario_id,browser=args.browser),args.out)
def cmd_codegen_status(args):
    from qa_pipeline.modules.playwright_ts_generator.codegen_capture import session_status
    return emit(session_status(args.session_id),args.out)
def cmd_codegen_stop(args):
    from qa_pipeline.modules.playwright_ts_generator.codegen_capture import stop_and_import_codegen_capture
    return emit(stop_and_import_codegen_capture(args.session_id),args.out)
def cmd_codex(args): return emit(codex_exec(args.prompt,cwd=args.framework or Path.cwd(),sandbox='workspace-write'),args.out)


def cmd_registry(args):
    from qa_pipeline.core.agent_registry import get_agent_registry
    return emit({'ok': True, 'count': len(get_agent_registry()), 'agents': get_agent_registry()}, args.out)

def cmd_platform_status(args):
    from qa_pipeline.agents.phase1_foundation.doctor import run_doctor
    from qa_pipeline.core.docker_stack import docker_status
    from qa_pipeline.integrations.observability import enterprise_stack_status, langsmith_status
    from qa_pipeline.mcp.playwright_mcp import mcp_status
    from qa_pipeline.agents.phase6_reporting_governance.model_validation_agent import model_validation_matrix
    from qa_pipeline.agents.phase6_reporting_governance.governance_agent import governance_checklist
    return emit({
        'ok': True,
        'environment': run_doctor(),
        'docker': docker_status(),
        'enterprise_stack': enterprise_stack_status(),
        'langsmith': langsmith_status(),
        'playwright_mcp': mcp_status(headless=args.headless, probe_server=args.probe_mcp),
        'model_validation': model_validation_matrix(),
        'governance': governance_checklist(),
        'note': 'GUI service is intentionally not started by this CLI build.'
    }, args.out)

def cmd_docker(args):
    from qa_pipeline.core.docker_stack import docker_status, docker_start, docker_stop, docker_logs, docker_pull
    if args.action == 'status': result=docker_status()
    elif args.action == 'start': result=docker_start(include_ollama=args.ollama, include_gui=False, include_observability=not args.no_observability, include_mcp=not args.no_mcp)
    elif args.action == 'stop': result=docker_stop()
    elif args.action == 'pull': result=docker_pull()
    else: result=docker_logs(args.service,args.tail)
    return emit(result,args.out)

def cmd_mcp_status(args):
    from qa_pipeline.mcp.playwright_mcp import mcp_status
    return emit(mcp_status(headless=args.headless,probe_server=args.probe_server,probe_timeout=args.timeout),args.out)

def cmd_jira_status(args):
    from qa_pipeline.integrations.jira_client import jira_status
    return emit(jira_status(args.base_url,args.username,os.getenv(args.token_env,'')),args.out)

def cmd_jira_fetch(args):
    from qa_pipeline.integrations.jira_client import JiraCredentials,JiraClient,epic_to_source_text
    creds=JiraCredentials.from_values(args.base_url,args.username,os.getenv(args.token_env,''))
    bundle=JiraClient(creds).fetch_epic_with_children(args.epic,max_results=args.max_results)
    text=epic_to_source_text(bundle)
    source_out=Path(args.source_out).expanduser().resolve() if args.source_out else ARTIFACTS/'jira'/f'{args.epic.lower()}-source.txt'
    source_out.parent.mkdir(parents=True,exist_ok=True); source_out.write_text(text,encoding='utf-8')
    result={'ok':True,'epic':args.epic.upper(),'child_count':bundle.get('count',0),'source_file':str(source_out),'search_attempts':bundle.get('search_attempts',[]),'jql_errors':bundle.get('jql_errors',[])}
    if args.generate_functional_tests:
        from qa_pipeline.agents.phase2_source_intake_rag.parallel_testcase_generation import generate_one_text_source
        result['functional_testcases']=generate_one_text_source(text,args.feature or args.epic.lower().replace('-','_'),'jira_epics',args.base_url)
    return emit(result,args.out)


def cmd_rollback(args):
    from .manual_rollback import rollback_pending
    result = rollback_pending(args.framework)
    print("")
    print("AstraHeal manual rollback")
    print("-------------------------")
    print(f"Status     : {'PASS' if result.get('ok') else 'FAILED'}")
    if result.get('restored_files'): print(f"Restored   : {len(result.get('restored_files') or [])}")
    if result.get('deleted_created_files'): print(f"Deleted new: {len(result.get('deleted_created_files') or [])}")
    print(f"Message    : {result.get('message') or ''}")
    print("")
    return 0 if result.get('ok') else 1

def cmd_functional_tests(args):
    from qa_pipeline.agents.phase2_source_intake_rag.parallel_testcase_generation import generate_one_text_source
    text=Path(args.source).expanduser().read_text(encoding='utf-8',errors='replace')
    return emit(generate_one_text_source(text,args.feature,args.source_type,args.base_url),args.out)

def cmd_parallel_functional_tests(args):
    from qa_pipeline.agents.phase2_source_intake_rag.parallel_testcase_generation import generate_parallel
    raw=read_json(args.items)
    items=raw.get('items') if isinstance(raw,dict) else raw
    if not isinstance(items,list): return emit({'ok':False,'message':'Expected JSON object with an items array.'},args.out)
    return emit(generate_parallel(items,args.source_type,args.base_url,args.workers),args.out)

def cmd_crawl(args):
    from qa_pipeline.agents.phase3_reuse_aware_codegen.dynamic_crawler import crawl_dynamic_page
    return emit(crawl_dynamic_page(args.base_url,args.feature,args.headed),args.out)

def cmd_review(args):
    from qa_pipeline.agents.phase4_review_execution.reviewer import run_review
    return emit(run_review(skip_npm=args.skip_npm),args.out)

def cmd_pr_metadata(args):
    from qa_pipeline.agents.phase4_review_execution.pr_automation import build_pr_metadata
    return emit(build_pr_metadata(args.feature),args.out)

def cmd_report(args):
    from qa_pipeline.agents.phase6_reporting_governance.reporter import generate_summary,generate_enterprise_html_report
    summary=generate_summary(); html=generate_enterprise_html_report()
    return emit({'ok':True,'summary':str(summary),'enterprise_html':str(html)},args.out)

def cmd_governance(args):
    from qa_pipeline.agents.phase6_reporting_governance.governance_agent import governance_checklist
    from qa_pipeline.agents.phase6_reporting_governance.model_validation_agent import model_validation_matrix
    from qa_pipeline.agents.phase6_reporting_governance.drift_maintenance_agent import check_drift
    return emit({'ok':True,'governance':governance_checklist(),'model_validation':model_validation_matrix(),'drift':check_drift()},args.out)

def build():
    p=argparse.ArgumentParser(prog='astra-codegen',description='Standalone AstraHeal Playwright TypeScript code-generation agent')
    sp=p.add_subparsers(dest='cmd',required=True)
    d=sp.add_parser('doctor'); d.add_argument('--framework',default=''); d.set_defaults(fn=lambda a:emit(doctor(ROLE,a.framework)))
    m=sp.add_parser('configure-mcp'); m.add_argument('--headless',action='store_true'); m.set_defaults(fn=lambda a:emit(configure_codex_mcp(a.headless)))
    c=sp.add_parser('configure', help='Required one-time target-framework configuration: base URL, routes, runtime readiness, and optional authenticated storage state.')
    c.add_argument('--framework',required=True); c.add_argument('--base-url',default=''); c.add_argument('--route',action='append',default=[],help='Named route name=/path or name=https://host/path; repeat as needed.')
    c.add_argument('--username',default=''); c.add_argument('--store-password',action='store_true',help='Prompt securely and store password in the OS keyring; never writes it to source/profile JSON.')
    c.add_argument('--capture-auth',action='store_true',help='Open Playwright once for manual login and save git-ignored storageState for authenticated grounding.')
    c.add_argument('--browser-strategy',default='standard',choices=['standard','chrome','cdp'],help='Browser strategy. standard preserves v1.4.8; chrome uses branded Google Chrome; cdp attaches MCP grounding to an existing remote-debugging Chrome.')
    c.add_argument('--cdp-endpoint',default='',help='CDP endpoint for --browser-strategy cdp, default http://127.0.0.1:9222.')
    c.add_argument('--profile',default='default'); c.add_argument('--feature',default=''); c.add_argument('--headless',action='store_true'); c.add_argument('--out',default=''); c.set_defaults(fn=cmd_configure)
    for name,fn in [('normalize',cmd_normalize),('generate',cmd_generate)]:
        x=sp.add_parser(name); x.add_argument('--source',required=True); x.add_argument('--feature',required=True); x.add_argument('--source-mode',default='auto',choices=['auto','bdd','gherkin','cucumber','jira']); x.add_argument('--out',default='')
        if name=='generate':
            x.add_argument('--spec-name',default='',help='Exact Playwright spec basename requested by the user. Defaults to --feature; e.g. sampletest -> sampletest.spec.ts.')
            x.add_argument('--framework',default=''); x.add_argument('--provider',default='codex'); x.add_argument('--model',default=''); x.add_argument('--base-url',default='')
            x.add_argument('--route',action='append',default=[],help='Optional named route name=/path; repeat as needed. Stored automatically for this framework.')
            x.add_argument('--capture-auth',action='store_true',help='Explicitly open a browser once to log in and save local storageState, then continue generation headlessly.')
            x.add_argument('--username',default=''); x.add_argument('--store-password',action='store_true',help='Advanced: securely store a fresh-login password in the OS keyring.')
            x.add_argument('--target-test-folder',default=''); x.add_argument('--target-page-file',default=''); x.add_argument('--target-locator-file',default=''); x.add_argument('--placement-mode',default='confirm_if_ambiguous')
            x.add_argument('--no-new-support-files',action='store_true'); x.add_argument('--no-validate',action='store_true'); x.add_argument('--walkthrough-evidence',action='store_true'); x.add_argument('--require-walkthrough',action='store_true')
            x.add_argument('--no-browser-grounding',action='store_true'); x.add_argument('--grounding-headless',action='store_true',help=argparse.SUPPRESS); x.add_argument('--show-browser',action='store_true',help='Advanced diagnostics only: show the grounding browser. Normal generation is headless.')
            x.add_argument('--grounding-read-only',action='store_true'); x.add_argument('--browser',default='chromium'); x.add_argument('--no-codegen-capture',action='store_true')
            x.add_argument('--bdd-output',default='auto',choices=['auto','playwright','cucumber','both']); x.add_argument('--approve-cucumber-runtime',action='store_true'); x.add_argument('--codex-review',action='store_true')
            x.add_argument('--module-name',default='',help='Target framework module, e.g. inventory or accountmanagement for RACPAD.')
            x.add_argument('--architecture-mode',default='strict',choices=['strict','auto','off'],help='strict enforces learned framework placement/reuse contracts; off preserves legacy generic behavior.')
            x.add_argument('--generation-engine',default='auto',choices=['auto','architecture-codex','compatibility'],help='auto prefers architecture-first Codex for every detected framework flavor; compatibility is allowed only for simple native Playwright layouts.')
            x.add_argument('--approve-framework-updates',default='',help='Exact token FRAMEWORK_UPDATE_APPROVED permits Codex to apply proposal-only foundation changes.')
            x.add_argument('--bootstrap-framework-deps',action='store_true',help='Run npm ci/install in the target framework before generation when declared Node dependencies are missing. Bundled generated-playwright is bootstrapped automatically.')
        x.set_defaults(fn=fn)
    r=sp.add_parser('rollback', help='Explicitly rollback the last failed Codegen change set. Never runs automatically.')
    r.add_argument('--framework',required=True); r.set_defaults(fn=cmd_rollback)
    a=sp.add_parser('analyze-framework'); a.add_argument('--framework',required=True); a.add_argument('--provider',default='codex'); a.add_argument('--model',default=''); a.add_argument('--base-url',default=''); a.add_argument('--out',default=''); a.set_defaults(fn=cmd_analyze)
    a=sp.add_parser('framework-profile'); a.add_argument('--framework',required=True); a.add_argument('--module-name',default=''); a.add_argument('--feature',default=''); a.add_argument('--out',default=''); a.set_defaults(fn=cmd_framework_profile)
    a=sp.add_parser('standards-check'); a.add_argument('--framework',required=True); a.add_argument('--module-name',default=''); a.add_argument('--feature',default=''); a.add_argument('--out',default=''); a.set_defaults(fn=cmd_standards_check)
    a=sp.add_parser('runtime-check'); a.add_argument('--framework',required=True); a.add_argument('--module-name',default=''); a.add_argument('--feature',default=''); a.add_argument('--runner',default='auto',choices=['auto','playwright_test','cucumber_js','hybrid']); a.add_argument('--output-mode',default='auto',choices=['auto','playwright','cucumber','both']); a.add_argument('--bootstrap',action='store_true'); a.add_argument('--out',default=''); a.set_defaults(fn=cmd_runtime_check)
    a=sp.add_parser('rules'); a.add_argument('--out',default=''); a.set_defaults(fn=cmd_rules)
    a=sp.add_parser('plan-generation'); a.add_argument('--source',required=True); a.add_argument('--feature',required=True); a.add_argument('--framework',required=True); a.add_argument('--module-name',default=''); a.add_argument('--source-mode',default='auto',choices=['auto','bdd','gherkin','cucumber','jira']); a.add_argument('--out',default=''); a.set_defaults(fn=cmd_plan_generation)
    s=sp.add_parser('codegen-start'); s.add_argument('--framework',required=True); s.add_argument('--feature',required=True); s.add_argument('--base-url',default=''); s.add_argument('--scenario-id',default=''); s.add_argument('--browser',default='chromium'); s.add_argument('--out',default=''); s.set_defaults(fn=cmd_codegen_start)
    s=sp.add_parser('codegen-status'); s.add_argument('--session-id',required=True); s.add_argument('--out',default=''); s.set_defaults(fn=cmd_codegen_status)
    s=sp.add_parser('codegen-stop'); s.add_argument('--session-id',required=True); s.add_argument('--out',default=''); s.set_defaults(fn=cmd_codegen_stop)
    c=sp.add_parser('codex'); c.add_argument('--framework',default=''); c.add_argument('--prompt',required=True); c.add_argument('--out',default=''); c.set_defaults(fn=cmd_codex)
    z=sp.add_parser('registry'); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_registry)
    z=sp.add_parser('platform-status'); z.add_argument('--headless',action='store_true'); z.add_argument('--probe-mcp',action='store_true'); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_platform_status)
    z=sp.add_parser('docker'); z.add_argument('action',choices=['status','start','stop','pull','logs']); z.add_argument('--ollama',action='store_true'); z.add_argument('--no-observability',action='store_true'); z.add_argument('--no-mcp',action='store_true'); z.add_argument('--service',default=''); z.add_argument('--tail',type=int,default=120); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_docker)
    z=sp.add_parser('mcp-status'); z.add_argument('--headless',action='store_true'); z.add_argument('--probe-server',action='store_true'); z.add_argument('--timeout',type=int,default=20); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_mcp_status)
    z=sp.add_parser('jira-status'); z.add_argument('--base-url',default=os.getenv('JIRA_URL','')); z.add_argument('--username',default=os.getenv('JIRA_USERNAME',os.getenv('JIRA_EMAIL',''))); z.add_argument('--token-env',default='JIRA_API_TOKEN'); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_jira_status)
    z=sp.add_parser('jira-fetch'); z.add_argument('--epic',required=True); z.add_argument('--base-url',default=os.getenv('JIRA_URL','')); z.add_argument('--username',default=os.getenv('JIRA_USERNAME',os.getenv('JIRA_EMAIL',''))); z.add_argument('--token-env',default='JIRA_API_TOKEN'); z.add_argument('--max-results',type=int,default=200); z.add_argument('--source-out',default=''); z.add_argument('--generate-functional-tests',action='store_true'); z.add_argument('--feature',default=''); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_jira_fetch)
    z=sp.add_parser('functional-tests'); z.add_argument('--source',required=True); z.add_argument('--feature',required=True); z.add_argument('--source-type',default='manual'); z.add_argument('--base-url',default=os.getenv('BASE_URL','')); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_functional_tests)
    z=sp.add_parser('parallel-functional-tests'); z.add_argument('--items',required=True); z.add_argument('--source-type',default='jira_epics'); z.add_argument('--base-url',default=os.getenv('BASE_URL','')); z.add_argument('--workers',type=int,default=4); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_parallel_functional_tests)
    z=sp.add_parser('crawl'); z.add_argument('--base-url',required=True); z.add_argument('--feature',default='feature'); z.add_argument('--headed',action='store_true'); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_crawl)
    z=sp.add_parser('review'); z.add_argument('--skip-npm',action='store_true'); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_review)
    z=sp.add_parser('pr-metadata'); z.add_argument('--feature',default='feature'); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_pr_metadata)
    z=sp.add_parser('report'); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_report)
    z=sp.add_parser('governance'); z.add_argument('--out',default=''); z.set_defaults(fn=cmd_governance)
    return p

def main():
    a=build().parse_args(); raise SystemExit(a.fn(a))
if __name__=='__main__': main()
