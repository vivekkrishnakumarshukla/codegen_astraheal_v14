# AstraHealAI Codegen Agent v1.4.10

Standalone framework-adaptive Playwright TypeScript code-generation agent using Codex CLI, Playwright MCP, robust locator intelligence, schema-free functional-testcase intake, live generated-test execution, bounded repair, retained failed-generation evidence, and explicit user-controlled rollback.

## Stable normal workflow

```cmd
scripts\setup.cmd
scripts\configure.cmd --framework "C:\path\to\framework" --base-url "https://qa.example.com"
scripts\generate.cmd --framework "C:\path\to\framework" --source "C:\TestCases\tests.xlsx" --feature sampletest
```

For login-required applications add `--capture-auth` to the configure command.

See `COMMON_WORKFLOW.md`. All other CLI commands are advanced diagnostics/integration utilities and are not required for normal operation.


## v1.4.10 optional Evaluation Kit

The stable Codegen workflow is unchanged. After generation, run `scripts\evaluation.cmd --framework "<repo>" --feature <feature>` to create deterministic + Codex CLI evaluation reports. See `EVALUATION_KIT.md`. DeepEval/Ragas are optional and are installed only with `scripts\setup-evaluation.cmd`.

## v1.4.9 truthful execution status and optional Chrome strategy

- Playwright test-level JSON decides `PASS`, `FAIL`, or `SKIPPED`; process exit code 0 alone is never reported as PASS.
- All-skipped generated tests are shown as `SKIPPED` with the exact Playwright skip annotation reason.
- `--browser-strategy chrome` is an opt-in configuration for sites that render differently in bundled Chromium; it uses branded Google Chrome for MCP grounding and generated-spec execution without editing `playwright.config.*`.
- `--browser-strategy cdp --cdp-endpoint http://127.0.0.1:9222` is available for MCP grounding against an already-running Chrome.
- Default `standard` behavior preserves v1.4.8.


## v1.4.8 stable performance and locator recovery

- Codex CLI remains the primary AI provider.
- One browser-intelligence pass: Codex invokes Playwright MCP only for unresolved UI interactions; the duplicate pre-Codex walkthrough is skipped during normal generation.
- Compact Codex context contains only relevant framework/testcase/reuse evidence.
- Git repositories use an incremental manual-rollback snapshot rather than hashing/copying the entire repository; pre-existing user changes remain protected.
- Configured npm/browser readiness is cached and reused.
- The generated user-named spec starts execution immediately after the lightweight architecture/import guard.
- Playwright execution streams concise activity and uses a 30-second default test timeout / 90-second global validation bound; environment variables can override these values.
- At most one Codex repair rerun occurs.
- Full metadata stays in audit/report artifacts instead of the console.


## v1.4.8 deterministic locator recovery

The normal three-command workflow is unchanged. Passing generated tests remain on the fast Codex/MCP path. If live execution fails for a locator-related reason, AstraHeal runs a deterministic testcase-aware browser re-grounding pass before the one Codex repair: all frames, open Shadow DOM, down/up lazy-load scrolling, nested scroll containers, semantic/stable-parent locator candidates, uniqueness/exact-element checks, and Playwright actionability trial checks. Final failures keep generated files and print a simple reason plus suggested fix; rollback remains explicit.
