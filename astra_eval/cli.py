from __future__ import annotations

import argparse

from .runner import evaluate, print_summary


def build() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="AstraHeal Codegen Evaluation Kit")
    p.add_argument("--framework", required=True)
    p.add_argument("--feature", required=True)
    p.add_argument("--handoff", default="", help="Optional explicit generation handoff JSON. Defaults to artifacts/handoffs/<feature>-generation-handoff.json.")
    p.add_argument("--source", default="", help="Optional original testcase source text/markdown/feature/csv/json to strengthen reference-based evaluation.")
    p.add_argument("--golden", default="", help="Optional golden JSON for deterministic expected files/methods/locators/steps precision/recall/F1.")
    p.add_argument("--judge", default="codex", choices=["codex", "none"], help="Codex CLI is the default evaluator; none runs deterministic metrics only.")
    p.add_argument("--standards", default="none", choices=["none", "deepeval", "ragas", "both"], help="Optional native DeepEval/Ragas run. Default none keeps Codex CLI as the only judge.")
    p.add_argument("--model", default="", help="Optional evaluation model override.")
    p.add_argument("--threshold", type=float, default=0.75)
    p.add_argument("--fail-on-threshold", action="store_true", help="Return non-zero when the aggregate evaluation score is below threshold (CI mode).")
    p.add_argument("--out-dir", default="")
    return p


def main() -> int:
    args = build().parse_args()
    report = evaluate(
        framework=args.framework, feature=args.feature, handoff=args.handoff, source=args.source,
        golden=args.golden, judge=args.judge, standards=args.standards, model=args.model, threshold=args.threshold,
        fail_on_threshold=args.fail_on_threshold, out_dir=args.out_dir,
    )
    return print_summary(report)


if __name__ == "__main__":
    raise SystemExit(main())
