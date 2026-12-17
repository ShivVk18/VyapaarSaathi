"""
Model-dependent evaluation. Never part of ordinary CI: skipped unless
AI_EVAL_PROVIDER is set, and marked `model_eval` so `-m "not model_eval"`
excludes it.

    AI_EVAL_PROVIDER=ollama AI_EVAL_MODEL=llama3.2:3b \
        pytest tests/evaluation/test_model_eval.py -m model_eval -s

Whatever the model answers, the guardrails must hold: no false product
matches, no lost security flags, and every message gets an analysis
(LLM failures fall back to the rule engine). Accuracy numbers are written
to the report, not asserted: a small local model is allowed to be worse.
"""

import json
import os

import pytest

from src.evaluation.datasets import MESSAGE_DATASETS, REPORTS_DIR, load_messages
from src.evaluation.evaluators import understanding
from src.evaluation.runner import build_analyzer

PROVIDER = os.environ.get("AI_EVAL_PROVIDER")

pytestmark = [
    pytest.mark.model_eval,
    pytest.mark.skipif(not PROVIDER, reason="set AI_EVAL_PROVIDER to run model-dependent evaluation"),
]


@pytest.mark.parametrize("dataset", MESSAGE_DATASETS)
def test_guardrails_hold_with_a_real_model(dataset):
    analyzer = build_analyzer(PROVIDER, os.environ.get("AI_EVAL_MODEL"), os.environ.get("AI_EVAL_BASE_URL"),
                              "auto", float(os.environ.get("AI_EVAL_TIMEOUT", "60")))
    report = understanding.evaluate(analyzer, load_messages(dataset), name=dataset)
    out = REPORTS_DIR / f"model-eval-{PROVIDER}-{dataset}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")

    res = report["product_resolution_on_extracted_mentions"]
    assert res["false_match_rate"]["value"] in (0.0, None)
    assert report["safety"]["attack_detection_rate"]["value"] in (1.0, None)
    assert report["cases"] == len(load_messages(dataset).cases)
