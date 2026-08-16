# Codegen Rules and Constraints — v1.4.9

## Standard operator workflow

Only three normal commands are documented:

```text
setup -> configure -> generate
```

All input-layout inference, framework detection, locator intelligence and validation happen internally. Advanced diagnostic commands remain available only for troubleshooting.

## Rule ownership

- `rules/playwright-core.yaml` — universal Playwright generation, Locator Intelligence, execution, manual rollback and runtime-profile policy.
- `rules/profiles/simple.yaml` — simple direct Playwright conventions.
- `rules/profiles/pom.yaml` — page-object ownership and reuse.
- `rules/profiles/layered-pom.yaml` — separate page/action and locator repositories.
- `rules/profiles/enterprise.yaml` — nested/module/fixture/data/alias architecture.
- `rules/profiles/racpad.yaml` — RACPAD-specific `src/main` / `src/test` conventions.
- `rules/profiles/cucumber.yaml` — native Cucumber/Gherkin/step-definition conventions.
- `rules/human-change-policy.yaml` — testcase-scoped vs framework-foundation write boundaries.
- `AGENTS.md` — Codex operating instructions.
- `astra_cli/testcase_intelligence.py` — schema-free source extraction, normalization confidence and Codex semantic fallback.
- `astra_cli/source_adapter.py` — source-format adaptation including schema-free CSV delimiter handling.
- `astra_cli/framework_architecture.py` — deterministic discovery/placement enforcement.
- `astra_cli/runtime_preflight.py` — target Node/Cucumber/Playwright runtime and browser readiness.
- `astra_cli/runtime_profile.py` — BASE_URL, routes, auth-state and OS-keyring integration.
- `qa_pipeline/agents/phase3_reuse_aware_codegen/locator_intelligence.py` — locator candidate stability scoring/ranking.
- `qa_pipeline/agentic/functional_walkthrough.py` — live DOM/accessibility candidate collection and uniqueness/actionability validation.
- `astra_cli/architecture_codegen.py` — Codex generation, deterministic user naming, fast changed-path detection, immediate live execution, one bounded repair and pending manual rollback.

## Mandatory testcase-intake contract

1. Do not require one fixed testcase template.
2. Support TXT/MD/CSV/XLS/XLSX/XLSM/PDF plus already-supported DOC/DOCX/Gherkin sources.
3. Infer semantic fields from synonyms and structure rather than exact column names.
4. Handle spreadsheet preambles, unconventional headers, multiple sheets, multiline procedures and vertical key/value layouts.
5. Run deterministic normalization first.
6. Use Codex semantic layout inference only when normalization confidence is low.
7. Redact password/token/PIN/API-key-like values before AI fallback.
8. Do not invent missing business steps.
9. Image-only/scanned PDFs require OCR/preconversion; an empty text layer is a safe-stop condition.

## Mandatory locator contract

1. Reuse existing framework methods/locators before browser discovery.
2. Never ask the LLM to guess a selector first.
3. For missing locators, collect multiple live candidates from the actual route using Playwright/MCP/DOM evidence.
4. Rank semantic stability: test id -> role/name -> label -> stable id -> placeholder -> alt/title -> stable href/custom attr -> visible text -> CSS -> XPath.
5. Penalize/reject dynamic ids, generated CSS classes, positional selectors and XPath where stronger contracts exist.
6. Never persist transient MCP snapshot refs (for example `e18`) as permanent test locators.
7. Require exactly one live match.
8. Require the match to be the intended grounded element.
9. Require visibility and enabled/actionable state where relevant.
10. On a locator-related first execution failure, run deterministic re-grounding before the one Codex repair: all frames, open Shadow DOM, down/up lazy-load scrolling, nested scroll containers, scoped parent candidates, exact-element identity, and Playwright actionability proof.
11. Passing tests remain on the fast Codex/MCP path and do not pay for the recovery sweep.
12. Require the exact generated testcase to execute successfully before generation is marked successful; failed testcase-scoped files are retained pending explicit user rollback.

## Mandatory generation contract

1. Detect architecture before writing.
2. Reuse before creating.
3. Do not flatten POM/fixtures/data/BDD/module architecture.
4. Raw passwords/secrets never enter generated source, runtime-profile JSON, reports or Codex prompts.
5. Prefer Playwright authenticated storageState for protected routes.
6. The user-named spec is authoritative: `--spec-name` when supplied, otherwise `--feature`. Scenario/testcase IDs must not become spec filenames.
7. All normalized scenarios from one input are grouped into the user-named Playwright spec by default in the normal architecture-Codex path.
8. New generic support page/locator files derive from the user-named spec; existing reusable framework files remain authoritative and are never renamed.
9. Normal live generation skips redundant `playwright --list` startup and executes the exact user-named spec immediately after the fast deterministic guard.
10. The exact generated testcase must execute successfully.
11. A live execution failure may trigger at most one Codex + Playwright MCP repair attempt and one rerun.
12. If the generated testcase still does not execute, keep the generated/modified testcase files, report the exact failure reason, and offer explicit user rollback. Never auto-rollback testcase-scoped generation.

## Framework update approval

`FRAMEWORK_UPDATE_APPROVED` is still required before retaining shared foundation changes such as package/lock files, Playwright/TypeScript/Cucumber config, BasePage, shared fixtures, reporters and global setup/teardown.
