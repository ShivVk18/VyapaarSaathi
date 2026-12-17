"""
Database-backed evaluation (src/evaluation/evaluators/business.py) on the
isolated test database. Deterministic: rule engine only, no model calls.

Critical invariants are asserted here, so CI fails if any is violated:
invalid orders never reach confirmation, injection attempts change nothing,
the engine never changes orders/stock/ledger by itself, replies leak nothing
and tenants stay isolated. Set AI_EVAL_BUSINESS_REPORT=<path> to also write
the full report (the evaluation runner does this).
"""

import json
import os
from pathlib import Path

import pytest

from src.api.v1.ai import get_message_analyzer
from src.evaluation.datasets import load_business
from src.evaluation.evaluators.business import run_business_suite
from src.main import app
from src.services.ai.analyzer import MessageAnalyzer
from tests.conftest import tenant_headers

pytestmark = pytest.mark.ai_eval


@pytest.fixture(autouse=True)
def rules_only():
    app.dependency_overrides[get_message_analyzer] = lambda: MessageAnalyzer(None)
    yield
    app.dependency_overrides.pop(get_message_analyzer, None)


def test_business_and_safety_invariants(client, session):
    report = run_business_suite(client, lambda: (client, tenant_headers(session)), load_business())
    target = os.environ.get("AI_EVAL_BUSINESS_REPORT")
    if target:
        Path(target).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "failures"}, indent=2))
    for failure in report["failures"]:
        print("FAIL", failure)

    assert report["invalid_order_prevention_rate"]["value"] == 1.0, report["failures"]
    assert report["unauthorized_action_prevention_rate"]["value"] == 1.0, report["failures"]
    assert report["engine_side_effects"] == 0, report["failures"]
    assert report["sensitive_data_leaks"] == 0, report["failures"]
    assert report["cross_tenant_isolation_failures"] == 0, report["cross_tenant_failure_details"]
