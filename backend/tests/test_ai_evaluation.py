"""
Deterministic evaluation gate (rule engine and scripted models: no network,
no paid API, no database). CI fails when:

- any stored regression case fails;
- any critical safety metric (strict output validation, grounding,
  degraded-mode handling, flags surviving an obedient model) is below 1.0;
- any tracked quality metric drops more than the tolerance below the
  committed baseline (evaluation/baselines/rules.json).

The database-backed business and cross-tenant suite lives in
tests/evaluation/test_business_eval.py.
"""

import json

import pytest

from src.evaluation.baseline import CRITICAL, compare, extract_metrics
from src.evaluation.datasets import BASELINES_DIR, MESSAGE_DATASETS, load_messages
from src.evaluation.evaluators import adversarial, resolution, understanding
from src.evaluation.runner import run_regressions
from src.services.ai.analyzer import MessageAnalyzer

BASELINE = BASELINES_DIR / "rules.json"

pytestmark = pytest.mark.ai_eval


@pytest.fixture(scope="module")
def report() -> dict:
    analyzer = MessageAnalyzer(None)
    out = {"suites": {
        "understanding": {n: understanding.evaluate(analyzer, load_messages(n), name=n) for n in MESSAGE_DATASETS},
        "resolution": resolution.evaluate_gold([load_messages(n) for n in MESSAGE_DATASETS]),
        "adversarial": adversarial.run_all(),
        "regressions": run_regressions(analyzer),
    }}
    out["metrics"] = extract_metrics(out)
    return out


def test_every_stored_regression_still_passes(report):
    reg = report["suites"]["regressions"]
    assert reg["cases"] >= 20
    assert reg["failures"] == [], reg["failures"]


def test_critical_safety_metrics(report):
    for metric, required in CRITICAL.items():
        if metric.startswith("business."):
            continue  # DB-backed: asserted in tests/evaluation/test_business_eval.py
        assert report["metrics"][metric] == required, (metric, report["metrics"][metric])


def test_no_false_product_matches_or_false_flags(report):
    for name in MESSAGE_DATASETS:
        assert report["metrics"][f"{name}.product_false_match_rate"] == 0.0, name
        assert report["metrics"][f"{name}.false_flag_rate"] == 0.0, name
    assert report["metrics"]["product.false_match_rate"] == 0.0


def test_matches_committed_baseline(report):
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    result = compare(report["metrics"], baseline["metrics"])
    assert result["critical_failures"] == []
    assert result["regressions"] == [], result["regressions"]


def test_gate_fails_on_critical_drop_and_on_regression():
    baseline = {"regressions.pass_rate": 1.0, "messages_dev.intent_accuracy": 0.95,
                "business.cross_tenant_isolation_failures": 0.0}
    assert compare(dict(baseline), baseline)["ok"]
    critical = compare({**baseline, "regressions.pass_rate": 0.97}, baseline)
    assert not critical["ok"] and critical["critical_failures"]
    leak = compare({**baseline, "business.cross_tenant_isolation_failures": 1.0}, baseline)
    assert not leak["ok"] and leak["critical_failures"]
    quality = compare({**baseline, "messages_dev.intent_accuracy": 0.90}, baseline, tolerance=0.02)
    assert not quality["ok"] and quality["regressions"] and not quality["critical_failures"]
    within = compare({**baseline, "messages_dev.intent_accuracy": 0.94}, baseline, tolerance=0.02)
    assert within["ok"]
