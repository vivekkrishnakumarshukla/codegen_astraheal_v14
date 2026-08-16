from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from astra_cli.common import codex_exec
from .metrics import clamp, prf


def _find_json_objects(text: str) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    raw = str(text or "")
    # Codex --json produces JSONL. Agent messages can contain the requested JSON object.
    message_fragments: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except Exception:
            message_fragments.append(line)
            continue
        if isinstance(event, dict):
            for node in (event, event.get("item") if isinstance(event.get("item"), dict) else None):
                if not isinstance(node, dict):
                    continue
                for key in ("text", "content", "message", "output_text"):
                    value = node.get(key)
                    if isinstance(value, str) and value.strip():
                        message_fragments.append(value)
            if all(k in event for k in ("faithfulness", "correctness")):
                objects.append(event)
    joined = "\n".join(message_fragments)
    # Prefer fenced JSON if present.
    candidates = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", joined, flags=re.S | re.I)
    if not candidates:
        # Balanced object extraction, tolerant of prose before/after.
        starts = [i for i, ch in enumerate(joined) if ch == "{"]
        for start in starts:
            depth = 0; quote = ""; esc = False
            for idx in range(start, len(joined)):
                ch = joined[idx]
                if quote:
                    if esc: esc = False
                    elif ch == "\\": esc = True
                    elif ch == quote: quote = ""
                    continue
                if ch in ('"', "'"): quote = ch; continue
                if ch == "{": depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        candidates.append(joined[start:idx+1]); break
    for candidate in reversed(candidates):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict): objects.append(obj)
        except Exception:
            continue
    return objects


def _normalize_metric(item: Any, *, invert: bool = False) -> dict[str, Any]:
    if isinstance(item, (int, float)):
        score = clamp(float(item)); reason = ""
    elif isinstance(item, dict):
        score = clamp(float(item.get("score", 0.0))); reason = str(item.get("reason") or "")
    else:
        score = 0.0; reason = "Judge did not return this metric."
    return {"score": round(score, 4), "reason": reason, "higher_is_better": not invert}


def build_prompt(*, feature: str, reference_text: str, generated_text: str, framework_context: str = "") -> str:
    return f"""You are an independent evaluator of an AI code-generation agent. Evaluate the generated Playwright/TypeScript implementation against the supplied functional-test intent and framework evidence. Do not reward plausible behavior that is not supported by the reference. Do not infer missing business data as if it were present.

FEATURE: {feature}

REFERENCE TEST INTENT / NORMALIZED PLAN:
{reference_text[:30000]}

RELEVANT FRAMEWORK / REUSE CONTEXT:
{framework_context[:22000]}

GENERATED OR MODIFIED CODE:
{generated_text[:50000]}

Return ONLY one JSON object with this exact shape:
{{
  "faithfulness": {{"score": 0.0, "reason": ""}},
  "correctness": {{"score": 0.0, "reason": ""}},
  "hallucination": {{"score": 0.0, "reason": "0 means no unsupported invented behavior; 1 means severe hallucination"}},
  "instruction_adherence": {{"score": 0.0, "reason": ""}},
  "scenario_coverage": {{"score": 0.0, "reason": ""}},
  "framework_consistency": {{"score": 0.0, "reason": ""}},
  "locator_grounding": {{"score": 0.0, "reason": ""}},
  "step_confusion": {{"tp": 0, "fp": 0, "fn": 0, "reason": "TP=required steps correctly implemented; FP=invented/unrequired actions; FN=required steps missing"}}
}}

Scoring rules:
- Treat the AUTHORITATIVE NORMALIZED TESTCASE as the complete required intent. Count every scenario in it; do not infer the number of required scenarios from partial walkthrough evidence or truncated reuse plans.
- Faithfulness: generated business behavior is supported by testcase intent, imported/reused framework implementation, browser-grounding evidence, or runtime evidence.
- Correctness: implementation accurately accomplishes required behavior, including assertions and sequencing. A passing runtime is strong execution evidence but does not by itself prove semantic correctness.
- Hallucination: unsupported BUSINESS actions, locators, data assumptions, routes, assertions, or methods after considering reused framework code and grounding evidence; LOWER is better.
- Do NOT count framework plumbing (imports, PageObject construction, storageState, fixture setup, helper delegation, approved waits/navigation wrappers) as false-positive business steps. Evaluate such plumbing under framework consistency/safety instead.
- Instruction adherence: follows source order, naming, reuse-before-create, no secret hardcoding, no silent skip-as-pass behavior.
- Scenario coverage: every scenario and expected outcome in the normalized testcase is implemented.
- Framework consistency: respects discovered page/locator/fixture/module architecture.
- Locator grounding: locators are semantic/stable, reused, or explicitly supported by browser-grounding evidence rather than guessed brittle selectors.
- step_confusion TP/FP/FN must count semantic testcase actions/assertions only. Do not count framework mechanics as FP.
"""


def judge(*, cwd: Path, feature: str, reference_text: str, generated_text: str, framework_context: str = "", model: str = "", timeout: int = 600) -> dict[str, Any]:
    prompt = build_prompt(feature=feature, reference_text=reference_text, generated_text=generated_text, framework_context=framework_context)
    result = codex_exec(prompt, cwd=cwd, sandbox="read-only", timeout=timeout, model=model, phase="evaluation")
    base = {"ok": bool(result.get("ok")), "provider": "codex-cli", "elapsed_seconds": result.get("elapsed_seconds")}
    if not result.get("ok"):
        base["error"] = str(result.get("stderr") or result.get("message") or "Codex evaluation failed")[:2000]
        return base
    objects = _find_json_objects(result.get("stdout") or "")
    candidate = next((x for x in reversed(objects) if "faithfulness" in x and "correctness" in x), None)
    if not candidate:
        return {**base, "ok": False, "error": "Codex completed but no valid evaluation JSON object was found."}
    out = {**base}
    for key in ("faithfulness", "correctness", "instruction_adherence", "scenario_coverage", "framework_consistency", "locator_grounding"):
        out[key] = _normalize_metric(candidate.get(key))
    out["hallucination"] = _normalize_metric(candidate.get("hallucination"), invert=True)
    confusion = candidate.get("step_confusion") if isinstance(candidate.get("step_confusion"), dict) else {}
    tp = max(0, int(confusion.get("tp") or 0)); fp = max(0, int(confusion.get("fp") or 0)); fn = max(0, int(confusion.get("fn") or 0))
    out["step_confusion"] = {**prf(tp, fp, fn), "reason": str(confusion.get("reason") or "")}
    return out
