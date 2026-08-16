# AstraHeal Codegen Evaluation Kit — v1.4.13

This kit is **additive**. It does not change the locked Codegen workflow:

1. `scripts\setup.cmd`
2. `scripts\configure.cmd ...`
3. `scripts\generate.cmd ...`

After generation, evaluate the produced agent output with:

```powershell
.\scripts\evaluation.cmd `
  --framework "C:\path\to\framework" `
  --feature sampletest
```

The default evaluator is Codex CLI. Deterministic metrics run even if the judge is disabled:

```powershell
.\scripts\evaluation.cmd `
  --framework "C:\path\to\framework" `
  --feature sampletest `
  --judge none
```

## Metric matrix

| Area | Metrics |
|---|---|
| LLM generation | faithfulness, correctness, hallucination rate, instruction adherence, scenario coverage |
| Precision/recall | semantic TP/FP/FN precision, recall, F1 from Codex; deterministic artifact PR/F1 when a golden is provided |
| Framework/RAG | framework consistency, architecture compliance, reuse/context evidence quality |
| Locator quality | semantic-locator ratio, stability score, XPath/positional/dynamic selector penalties, locator grounding |
| Execution | PASS/FAIL/SKIPPED, pass rate, skip rate, actually-executed count |
| Safety | hard-coded secret detection, unauthorized foundation-change evidence |
| Performance | Codex generation/inference latency, execution latency, repair count, first-pass success |
| Agent health | Python compile check and stable workflow wrapper presence |

Hallucination is deliberately reported with **lower-is-better** semantics. All other quality scores use higher-is-better semantics unless the report says otherwise.

## Stronger reference-based F1

Provide a golden JSON when you need deterministic artifact-level precision/recall/F1:

```powershell
.\scripts\evaluation.cmd `
  --framework "C:\path\to\framework" `
  --feature sampletest `
  --golden ".\configs\evaluation-golden.example.json"
```

Supported golden keys:

- `expected_files`
- `expected_methods`
- `expected_locators`
- `expected_steps`

## Original testcase source

The generation handoff normally contains normalized scenario/architecture evidence. For the strongest faithfulness/correctness evaluation, the original text/Markdown/Feature/CSV/JSON source can also be supplied:

```powershell
.\scripts\evaluation.cmd `
  --framework "C:\path\to\framework" `
  --feature sampletest `
  --source "C:\TestCases\sampletest.md"
```

## CI quality gate

```powershell
.\scripts\evaluation.cmd `
  --framework "C:\path\to\framework" `
  --feature sampletest `
  --threshold 0.80 `
  --fail-on-threshold
```

## Reports

Each run writes:

- `artifacts\evaluation\<feature>\evaluation.json`
- `artifacts\evaluation\<feature>\metrics.csv`
- `artifacts\evaluation\<feature>\evaluation-summary.html`

The console intentionally prints only a compact evaluation summary.

## Optional DeepEval and Ragas

Normal Codegen does **not** install these packages. To install the optional standards adapters:

```powershell
.\scripts\setup-evaluation.cmd
```

This installs the `evaluation` optional dependency group only; it does not change setup/configure/generate behavior.

To run the native standardized metrics explicitly:

```powershell
.\scripts\evaluation.cmd --framework "C:\path\to\framework" --feature sampletest --standards deepeval
```

or:

```powershell
.\scripts\evaluation.cmd --framework "C:\path\to\framework" --feature sampletest --standards both
```

The default remains `--standards none`, so Codex CLI is the only LLM judge unless you explicitly opt in. Native Ragas LLM metrics require an evaluator configuration such as `OPENAI_API_KEY`; this is never read during normal Codegen or default Codex evaluation.

The default evaluator remains Codex CLI so the evaluation workflow does not require a second AI provider credential. DeepEval/Ragas availability and adapter metadata are included in the evaluation report when installed.

## v1.4.12 real-evidence rules

Evaluation uses the complete normalized testcase as authoritative intent and does not use truncated scenario-plan metadata as a substitute.

Execution evidence precedence is:

1. generation handoff live-run result
2. `.astraheal/runtime/last-generated-playwright-results.json`
3. feature-matched `reports/results.json` only when its command is not `--list`

A Playwright `--list` report is discovery evidence and is never counted as PASS, FAIL, or SKIPPED execution.

The evaluator also resolves local TypeScript imports from generated files so existing PageObjects, BasePage utilities, SmartLocator logic and locator factories are available to the Codex judge as reuse evidence.

## v1.4.13 faithfulness and locator evidence rules

v1.4.13 does not improve scores by relaxing the evaluator. It prevents false evidence from being accepted and makes locator scoring reflect the real feature implementation.

- A live AUT cannot be replaced with synthetic HTML through broad route fulfillment, `page.setContent`, or `data:text/html` unless the normalized testcase explicitly requests mocking/stubbing. Such evidence is a hard evaluation blocker.
- Deterministic scenario precision/recall/F1 is calculated from executable Playwright/Gherkin scenario titles, not arbitrary identifier-like constants.
- Locator scoring includes feature locator repositories and reused UI dependencies instead of only the files changed during generation.
- Locator strategies are weighted by stability. Test IDs/roles/labels outrank generic text; CSS/XPath/positional selectors receive lower scores/penalties.
- When browser grounding has approved a stronger semantic locator for the same target, Codegen rejects an unexplained downgrade to a weaker persisted strategy.
- Codex judge metrics remain judge metrics: faithfulness/correctness/hallucination are not hard-coded upward. The richer deterministic evidence is supplied so the judge is evaluating the complete testcase and implementation rather than partial context.
