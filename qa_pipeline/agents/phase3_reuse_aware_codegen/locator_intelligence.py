from __future__ import annotations

"""Deterministic locator ranking policy used by Codegen browser grounding.

The LLM may reason about business intent, but it does not get to invent a
permanent selector.  Candidate locators come from the live page/framework and
are ranked here.  The browser walkthrough independently checks uniqueness,
visibility/actionability and exact-element identity before accepting a locator.
"""

import re
from typing import Any

_BASE_SCORES = {
    "testId": 100,
    "role": 96,
    "scoped_testid": 95,
    "scoped_id": 93,
    "scoped_role_text": 91,
    "label": 94,
    "stable_id": 90,
    "placeholder": 86,
    "alt": 84,
    "title": 82,
    "href": 80,
    "custom_attr": 78,
    "text": 74,
    "css": 55,
    "xpath": 25,
    "positional": 5,
}

_DYNAMIC_ID_RE = re.compile(r"(?:\d{5,}|[a-f0-9]{12,}|(?:react|ember|mui|chakra|radix)[-_]?[a-z0-9]{5,})", re.I)
_DYNAMIC_CLASS_RE = re.compile(r"(?:css|sc|chakra|mui|emotion)[-_][a-z0-9]{5,}|[a-f0-9]{8,}", re.I)
_POSITIONAL_RE = re.compile(r"(?:nth\(|nth-child|nth-of-type|:eq\(|\[[0-9]+\])", re.I)
_XPATH_RE = re.compile(r"^\s*(?://|/|\()")


def _strategy_kind(candidate: dict[str, Any]) -> str:
    strategy = str(candidate.get("strategy") or "").strip()
    value = str(candidate.get("value") or "").strip()
    source = str(candidate.get("source") or "").strip()
    if strategy == "css":
        if source == "stable_id" or (value.startswith("#") and not _DYNAMIC_ID_RE.search(value)):
            return "stable_id"
        if source == "href":
            return "href"
        if source == "custom_attr" or re.search(r"\[(?:data-qa|data-cy|data-test|data-automation|name)=", value, re.I):
            return "custom_attr"
        if _POSITIONAL_RE.search(value):
            return "positional"
    if strategy == "xpath" or _XPATH_RE.search(value):
        return "xpath"
    return strategy


def instability_reasons(candidate: dict[str, Any]) -> list[str]:
    value = str(candidate.get("value") or "").strip()
    kind = _strategy_kind(candidate)
    reasons: list[str] = []
    if kind == "positional" or _POSITIONAL_RE.search(value):
        reasons.append("positional_selector")
    if kind in {"css", "stable_id"} and value.startswith("#") and _DYNAMIC_ID_RE.search(value):
        reasons.append("probable_dynamic_id")
    if kind == "css" and _DYNAMIC_CLASS_RE.search(value):
        reasons.append("probable_generated_css_class")
    if kind == "xpath":
        reasons.append("xpath_last_resort")
    if len(value) > 220:
        reasons.append("selector_too_long")
    if "data-astraheal-walkthrough-id" in value:
        reasons.append("temporary_snapshot_marker")
    return reasons


def score_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    kind = _strategy_kind(candidate)
    base = int(_BASE_SCORES.get(kind, 45))
    confidence = float(candidate.get("confidence") or 0.0)
    # Confidence refines ordering without overpowering semantic stability.
    score = base + int(round(max(0.0, min(confidence, 1.0)) * 5))
    reasons = instability_reasons(candidate)
    penalties = {
        "positional_selector": 55,
        "probable_dynamic_id": 55,
        "probable_generated_css_class": 35,
        "xpath_last_resort": 25,
        "selector_too_long": 15,
        "temporary_snapshot_marker": 100,
    }
    for reason in reasons:
        score -= penalties.get(reason, 0)
    if candidate.get("exact"):
        score += 2
    score = max(0, min(105, score))
    return {
        **candidate,
        "stability_kind": kind,
        "stability_score": score,
        "instability_reasons": reasons,
    }


def rank_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ranked = [score_candidate(item) for item in candidates if str(item.get("strategy") or "").strip() and str(item.get("value") or "").strip()]
    ranked.sort(key=lambda item: (-int(item.get("stability_score") or 0), -float(item.get("confidence") or 0.0)))
    return ranked


def approval_summary(candidate: dict[str, Any], validation: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a compact audit record for reports/prompts without DOM internals."""
    return {
        "strategy": candidate.get("strategy"),
        "role": candidate.get("role", ""),
        "value": candidate.get("value", ""),
        "scope_strategy": candidate.get("scope_strategy", ""),
        "scope_role": candidate.get("scope_role", ""),
        "scope_value": candidate.get("scope_value", ""),
        "frame_selector": candidate.get("frame_selector", ""),
        "stability_kind": candidate.get("stability_kind") or _strategy_kind(candidate),
        "stability_score": int(candidate.get("stability_score") or score_candidate(candidate).get("stability_score") or 0),
        "instability_reasons": list(candidate.get("instability_reasons") or instability_reasons(candidate)),
        "uniqueness_verified": any(bool(x.get("approved")) and int(x.get("count") or 0) == 1 for x in validation),
        "runtime_validation": validation,
    }
