from __future__ import annotations

import importlib.util
import os
from typing import Any


def availability() -> dict[str, Any]:
    return {
        "deepeval": {"installed": importlib.util.find_spec("deepeval") is not None, "purpose": "standard LLM/RAG/agent evaluation metrics"},
        "ragas": {"installed": importlib.util.find_spec("ragas") is not None, "purpose": "RAG/retrieval/factual correctness metrics"},
        "rapidfuzz": {"installed": importlib.util.find_spec("rapidfuzz") is not None, "purpose": "optional non-LLM similarity metrics"},
    }


def deepeval_note() -> dict[str, Any]:
    available = availability()["deepeval"]["installed"]
    return {
        "available": available,
        "status": "AVAILABLE" if available else "OPTIONAL_NOT_INSTALLED",
        "metrics_supported": [
            "Faithfulness", "Hallucination", "Answer Relevancy", "Contextual Precision", "Contextual Recall", "G-Eval correctness"
        ],
        "note": (
            "DeepEval is optional and is not imported by the Codegen runtime. Install the evaluation extra to use its native runner. "
            "The default AstraHeal judge remains Codex CLI so normal Codegen does not require a second API credential."
        ),
    }


def ragas_note() -> dict[str, Any]:
    available = availability()["ragas"]["installed"]
    return {
        "available": available,
        "status": "AVAILABLE" if available else "OPTIONAL_NOT_INSTALLED",
        "metrics_supported": ["Faithfulness", "Context Precision", "Context Recall", "Factual Correctness"],
        "note": (
            "Ragas is optional and isolated from normal Codegen dependencies. Its native LLM-based runner requires OPENAI_API_KEY (or an adapted evaluator provider)."
        ),
    }


def run_deepeval(*, user_input: str, actual_output: str, expected_output: str, retrieval_context: str, model: str = "") -> dict[str, Any]:
    """Run native DeepEval metrics only when explicitly requested.

    This function intentionally imports DeepEval lazily so normal Codegen never
    acquires a runtime dependency on it.
    """
    if not availability()["deepeval"]["installed"]:
        return {"ok": False, "status": "OPTIONAL_NOT_INSTALLED", "message": "Run scripts\\setup-evaluation.cmd first."}
    try:
        from deepeval.metrics import (
            AnswerRelevancyMetric, ContextualPrecisionMetric, ContextualRecallMetric,
            FaithfulnessMetric, GEval, HallucinationMetric,
        )
        from deepeval.test_case import LLMTestCase, SingleTurnParams
        kwargs = {"model": model} if str(model or "").strip() else {}
        test_case = LLMTestCase(
            input=user_input,
            actual_output=actual_output,
            expected_output=expected_output,
            retrieval_context=[retrieval_context],
            context=[expected_output, retrieval_context],
        )
        metrics = {
            "faithfulness": FaithfulnessMetric(**kwargs),
            "hallucination": HallucinationMetric(**kwargs),
            "answer_relevancy": AnswerRelevancyMetric(**kwargs),
            "contextual_precision": ContextualPrecisionMetric(**kwargs),
            "contextual_recall": ContextualRecallMetric(**kwargs),
            "correctness": GEval(
                name="Codegen Correctness",
                criteria="Determine whether the generated Playwright implementation correctly satisfies the expected functional-test behavior without inventing unsupported behavior.",
                evaluation_params=[SingleTurnParams.INPUT, SingleTurnParams.ACTUAL_OUTPUT, SingleTurnParams.EXPECTED_OUTPUT],
                **kwargs,
            ),
        }
        results: dict[str, Any] = {}
        for name, metric in metrics.items():
            metric.measure(test_case)
            results[name] = {"score": float(metric.score), "reason": str(getattr(metric, "reason", "") or "")}
        return {"ok": True, "provider": "deepeval", "metrics": results}
    except Exception as exc:
        return {"ok": False, "status": "ERROR", "message": f"{type(exc).__name__}: {exc}"}


def run_ragas(*, user_input: str, actual_output: str, expected_output: str, retrieval_context: str, model: str = "") -> dict[str, Any]:
    """Run native Ragas collection metrics when explicitly requested.

    Ragas' current collection API needs an evaluator LLM. This adapter uses the
    user's OPENAI_API_KEY only when they explicitly choose --standards ragas/both;
    it is never touched by normal Codegen or the default Codex evaluation.
    """
    if not availability()["ragas"]["installed"]:
        return {"ok": False, "status": "OPTIONAL_NOT_INSTALLED", "message": "Run scripts\\setup-evaluation.cmd first."}
    if not os.getenv("OPENAI_API_KEY"):
        return {"ok": False, "status": "EVALUATOR_NOT_CONFIGURED", "message": "Ragas native LLM metrics require OPENAI_API_KEY or a custom Ragas evaluator adapter."}
    try:
        from openai import AsyncOpenAI
        from ragas.llms import llm_factory
        from ragas.metrics.collections import ContextPrecision, ContextRecall, FactualCorrectness, Faithfulness
        client = AsyncOpenAI()
        eval_model = str(model or os.getenv("ASTRAHEAL_RAGAS_MODEL") or "gpt-4o-mini")
        llm = llm_factory(eval_model, client=client)
        scorers = {
            "faithfulness": (Faithfulness(llm=llm), {"user_input": user_input, "response": actual_output, "retrieved_contexts": [retrieval_context]}),
            "factual_correctness": (FactualCorrectness(llm=llm), {"user_input": user_input, "response": actual_output, "reference": expected_output}),
            "context_precision": (ContextPrecision(llm=llm), {"user_input": user_input, "reference": expected_output, "retrieved_contexts": [retrieval_context]}),
            "context_recall": (ContextRecall(llm=llm), {"user_input": user_input, "reference": expected_output, "retrieved_contexts": [retrieval_context]}),
        }
        results: dict[str, Any] = {}
        for name, (scorer, kwargs) in scorers.items():
            res = scorer.score(**kwargs)
            value = float(getattr(res, "value", res))
            results[name] = {"score": value, "reason": str(getattr(res, "reason", "") or "")}
        return {"ok": True, "provider": "ragas", "model": eval_model, "metrics": results}
    except Exception as exc:
        return {"ok": False, "status": "ERROR", "message": f"{type(exc).__name__}: {exc}"}
