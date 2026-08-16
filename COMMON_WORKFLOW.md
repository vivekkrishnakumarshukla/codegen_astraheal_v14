# AstraHeal Codegen v1.4.10 — Stable Workflow

The normal operator workflow is permanently limited to these three Windows commands.

## 1. Setup once

```cmd
scripts\setup.cmd
```

## 2. Configure each target framework once

Login-free application:

```cmd
scripts\configure.cmd ^
 --framework "C:\path\to\framework" ^
 --base-url "https://qa.example.com"
```

Login-required application:

```cmd
scripts\configure.cmd ^
 --framework "C:\path\to\framework" ^
 --base-url "https://qa.example.com" ^
 --capture-auth
```

Optional application routes may be added with repeated `--route "name=/path"` arguments.
Configuration remains at `.astraheal\runtime-profile.json`; authenticated browser state remains at `.astraheal\auth\default.storage-state.json`.

## 3. Generate, validate, and execute

```cmd
scripts\generate.cmd ^
 --framework "C:\path\to\framework" ^
 --source "C:\TestCases\tests.xlsx" ^
 --feature sampletest
```

`--feature sampletest` produces `sampletest.spec.ts` unless `--spec-name` explicitly overrides the physical spec name. Existing reusable framework pages/locators are reused; only genuinely new generic support files derive from the requested spec name.

Normal generation uses Codex CLI as the primary architecture-aware generator, Playwright MCP only when live UI grounding is needed, concise live progress streaming, immediate exact-spec execution, at most one AI repair rerun, and retention of failed generated files. Rollback is offered explicitly to the user and is never automatic after generation/test failure.

No additional setup, profiling, runtime-check, MCP-status, or plan-generation command is required for normal operation.


## Locator-failure recovery (automatic; no new command)

If the first live execution fails because of a locator, the same `generate.cmd` run automatically performs deterministic live re-grounding (frame/Shadow DOM aware, down/up lazy scrolling, scoped locator ranking, uniqueness and actionability proof), gives the approved evidence to the single Codex repair, and reruns the exact generated spec once. If it still fails, files are retained and the console/report provides a simple failure reason and suggested fix. The setup/configure/generate commands do not change.


## Optional browser strategy for sites that do not render correctly in bundled Chromium

The default remains unchanged. Only for a site such as Hilton, configure the framework once with branded Google Chrome:

```cmd
scripts\configure.cmd ^
 --framework "C:\path\to\framework" ^
 --base-url "https://www.hilton.com/" ^
 --browser-strategy chrome
```

Generation remains the same `scripts\generate.cmd` command. This option does not edit `playwright.config.*`; it applies Chrome to MCP grounding and the newly generated spec.

Execution results are reported from Playwright test-level JSON as `PASS`, `FAIL`, or `SKIPPED`. A process exit code of zero is no longer sufficient to claim PASS.


## Optional post-generation evaluation

Evaluation is additive and does not change Steps 1–3 above. After generation you may run:

```powershell
.\scripts\evaluation.cmd --framework "C:\path\to\framework" --feature sampletest
```

See `EVALUATION_KIT.md` for metrics, golden-reference F1, CI thresholds, and optional DeepEval/Ragas adapters.
