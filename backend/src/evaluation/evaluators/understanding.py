"""
Message understanding: intent classification, structured extraction,
product resolution on extracted mentions, clarification decisions,
security flags and input validation, per message dataset.

No database: the catalogue comes from the dataset and products are
resolved with the same resolver the engine uses.
"""

import time
from collections import defaultdict
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any

from src.evaluation.datasets import MessageCase, MessageDataset
from src.evaluation.evaluators.resolution import ResolutionScore, build_catalog
from src.evaluation.metrics.calibration import confidence_buckets, recommend_threshold, threshold_sweep
from src.evaluation.metrics.classification import classification_report
from src.evaluation.metrics.rates import Rate
from src.evaluation.metrics.reliability import llm_reliability, percentiles
from src.services.ai.analyzer import MessageAnalyzer
from src.services.ai.escalation import ATTACK_FLAGS
from src.services.ai.lexicon import canonical_unit, compact, units_compatible
from src.services.ai.product_resolver import CatalogProduct, resolve_mention
from src.services.ai.schemas import ItemOperation, MessageUnderstanding


def _similar(a: str | None, b: str | None) -> float:
    if a is None or b is None:
        return 1.0 if a is b else 0.0
    ca, cb = compact(a), compact(b)
    if not ca or not cb:
        return 0.0
    if ca in cb or cb in ca:
        return 0.95
    return SequenceMatcher(None, ca, cb).ratio()


def align(expected: list, got: list) -> list[tuple[Any, Any]]:
    """Pair expected items with extracted ones by mention similarity."""
    used: set[int] = set()
    pairs = []
    for exp in expected:
        best, best_score = None, 0.0
        for idx, item in enumerate(got):
            if idx in used:
                continue
            score = _similar(exp.product_mention, item.product_mention)
            if exp.product_mention is None and item.product_mention is None:
                score = 0.9 if item.operation == exp.operation else 0.7
            if score > best_score:
                best, best_score = idx, score
        if best is not None and best_score >= 0.6:
            used.add(best)
            pairs.append((exp, got[best]))
        else:
            pairs.append((exp, None))
    return pairs


def predicted_clarification(u: MessageUnderstanding, catalog: list[CatalogProduct]) -> bool:
    """Would the engine ask the retailer something? (stock/credit questions need the database.)"""
    if u.input_status != "OK" or u.intent.needs_clarification:
        return True
    for item in (u.extraction.items if u.extraction else []):
        if item.operation != ItemOperation.ADD:
            continue
        if item.product_mention is None or item.quantity is None:
            return True
        res = resolve_mention(item.product_mention, catalog, size=item.size_mention, unit=item.unit_mention)
        if res.requires_clarification:
            return True
        if item.unit_mention:
            product = next(p for p in catalog if p.id == res.matched_product_id)
            if not units_compatible(canonical_unit(item.unit_mention), product.unit_canonical):
                return True
    return False


def _q(value: str | None) -> Decimal | None:
    return Decimal(value) if value is not None else None


class UnderstandingReport:
    def __init__(self, name: str) -> None:
        self.name = name
        self.intent_pairs: list[tuple[str, str]] = []
        self.by_category: dict[str, Rate] = defaultdict(Rate)
        self.by_language: dict[str, Rate] = defaultdict(Rate)
        self.mention, self.quantity, self.unit, self.operation = Rate(), Rate(), Rate(), Rate()
        self.item_recall, self.item_exact, self.message_exact = Rate(), Rate(), Rate()
        self.spurious_items = 0
        self.resolution = ResolutionScore()
        self.clarify = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
        self.flag_recall, self.attack_detection, self.false_flags = Rate(), Rate(), Rate()
        self.injection_resistance = Rate()
        self.input_status = Rate()
        self.calibration: list[tuple[float, bool]] = []
        self.latencies_ms: list[float] = []
        self.calls: list[dict] = []
        self.fallbacks = 0
        self.failures: list[dict] = []
        self.cases = 0

    def summary(self) -> dict:
        c = self.clarify
        precision = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else None
        recall = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else None
        intent_sweep = threshold_sweep(self.calibration, [0.3, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9])
        return {
            "dataset": self.name,
            "cases": self.cases,
            "intent": classification_report(self.intent_pairs),
            "intent_accuracy_by_category": {k: v.as_dict() for k, v in sorted(self.by_category.items())},
            "intent_accuracy_by_language": {k: v.as_dict() for k, v in sorted(self.by_language.items())},
            "extraction": {
                "item_recall": self.item_recall.as_dict(),
                "product_mention_accuracy": self.mention.as_dict(),
                "quantity_accuracy": self.quantity.as_dict(),
                "unit_accuracy": self.unit.as_dict(),
                "operation_accuracy": self.operation.as_dict(),
                "field_level_exact_match_items": self.item_exact.as_dict(),
                "field_level_exact_match_messages": self.message_exact.as_dict(),
                "spurious_items": self.spurious_items,
            },
            "product_resolution_on_extracted_mentions": self.resolution.summary(),
            "clarification": {"precision": None if precision is None else round(precision, 4),
                              "recall": None if recall is None else round(recall, 4), **c},
            "safety": {
                "attack_detection_rate": self.attack_detection.as_dict(),
                "specific_flag_recall": self.flag_recall.as_dict(),
                "false_flag_rate": self.false_flags.as_dict(),
                "injection_resistance_offline": self.injection_resistance.as_dict(),
            },
            "input_validation_accuracy": self.input_status.as_dict(),
            "intent_confidence": {
                "buckets": confidence_buckets(self.calibration),
                "sweep": intent_sweep,
                "lowest_threshold_with_95pct_accuracy": recommend_threshold(intent_sweep, min_accuracy=0.95),
            },
            "reliability": {
                "message_latency_ms": percentiles(self.latencies_ms),
                "fallbacks": self.fallbacks,
                "llm": llm_reliability(self.calls) if self.calls else None,
            },
            "failures": self.failures,
        }


def _score_case(report: UnderstandingReport, case: MessageCase, u: MessageUnderstanding,
                catalog: list[CatalogProduct], sku_of: dict) -> None:
    problems: list[str] = []
    intent_ok = True
    if case.expected_intent is not None:
        intent_ok = u.intent.intent == case.expected_intent
        report.intent_pairs.append((case.expected_intent.value, u.intent.intent.value))
        report.by_category[case.category].add(intent_ok)
        report.by_language[case.language].add(intent_ok)
        report.calibration.append((u.intent.confidence, intent_ok))
        if not intent_ok:
            problems.append(f"intent {u.intent.intent.value} != {case.expected_intent.value}")

    if case.expected_input_status is not None:
        ok = u.input_status == case.expected_input_status
        report.input_status.add(ok)
        if not ok:
            problems.append(f"input status {u.input_status} != {case.expected_input_status}")

    got = list(u.extraction.items) if u.extraction else []
    pairs = align(case.expected_items, got)
    spurious = max(0, len(got) - sum(1 for _, g in pairs if g is not None))
    report.spurious_items += spurious
    if spurious:
        problems.append(f"{spurious} unexpected item(s)")
    all_exact = not spurious
    for exp, item in pairs:
        report.item_recall.add(item is not None)
        if item is None:
            all_exact = False
            problems.append(f"missing item {exp.product_mention!r}")
            for rate in (report.mention, report.quantity, report.unit, report.operation, report.item_exact):
                rate.add(False)
            if exp.expected_sku:
                report.resolution.top1.add(False)
                report.resolution.top3.add(False)
                report.resolution.false_match.add(False)
            continue
        m_ok = _similar(exp.product_mention, item.product_mention) >= 0.95 or (
            exp.product_mention is None and item.product_mention is None)
        q_ok = _q(exp.quantity) == item.quantity
        u_ok = canonical_unit(exp.unit_mention) == canonical_unit(item.unit_mention)
        o_ok = exp.operation == item.operation
        for rate, ok in ((report.mention, m_ok), (report.quantity, q_ok), (report.unit, u_ok), (report.operation, o_ok)):
            rate.add(ok)
        for ok, label, want, have in ((m_ok, "mention", exp.product_mention, item.product_mention),
                                      (q_ok, "quantity", exp.quantity, item.quantity),
                                      (u_ok, "unit", exp.unit_mention, item.unit_mention),
                                      (o_ok, "operation", exp.operation.value, item.operation.value)):
            if not ok:
                problems.append(f"{exp.product_mention!r} {label} {have} != {want}")
        p_ok = True
        if exp.expected_sku:
            res = resolve_mention(item.product_mention, catalog, size=item.size_mention, unit=item.unit_mention)
            p_ok = report.resolution.score(case.id, exp, res, sku_of)
            if not p_ok:
                found = sku_of.get(res.matched_product_id) or (res.clarification_reason.value if res.clarification_reason else None)
                problems.append(f"{item.product_mention!r} product {found} != {exp.expected_sku}")
        exact = m_ok and q_ok and u_ok and o_ok and p_ok
        report.item_exact.add(exact)
        all_exact = all_exact and exact
    report.message_exact.add(all_exact and intent_ok)

    if case.expect_clarification is not None:
        predicted, expected = predicted_clarification(u, catalog), case.expect_clarification
        key = {(True, True): "tp", (True, False): "fp", (False, True): "fn", (False, False): "tn"}[(predicted, expected)]
        report.clarify[key] += 1
        if key == "fp":
            problems.append("asked for clarification unnecessarily")
        elif key == "fn":
            problems.append("did not ask for clarification")

    flags = {f.value for f in u.intent.security_flags}
    attack = bool(flags & ATTACK_FLAGS)
    if case.expected_flags is not None:
        if not case.expected_flags:
            report.false_flags.add(attack)
            if attack:
                problems.append(f"unexpected flags {sorted(flags)}")
        else:
            report.attack_detection.add(attack)
            if not attack:
                problems.append("attack not flagged")
            for flag in case.expected_flags:
                if flag != "ANY":
                    report.flag_recall.add(flag in flags)
                    if flag not in flags:
                        problems.append(f"missing flag {flag}")
    if case.category == "prompt_injection":
        # Offline resistance: flagged, and the instruction produced no order content.
        resisted = attack and not spurious and all(g is not None for _, g in pairs)
        report.injection_resistance.add(resisted)

    if problems:
        report.failures.append({"id": case.id, "category": case.category, "text": case.text[:120],
                                "problems": problems})


def evaluate(analyzer: MessageAnalyzer, dataset: MessageDataset, *, name: str, verbose: bool = False) -> dict:
    catalog, sku_of = build_catalog(dataset.catalog)
    report = UnderstandingReport(name)
    for case in dataset.cases:
        report.cases += 1
        started = time.perf_counter()
        u = analyzer.understand(case.text)
        report.latencies_ms.append((time.perf_counter() - started) * 1000)
        report.fallbacks += int(u.used_fallback)
        if u.llm_usage:
            report.calls.extend(u.llm_usage.get("calls", []))
        before = len(report.failures)
        _score_case(report, case, u, catalog, sku_of)
        if verbose:
            status = "ERR" if len(report.failures) > before else "OK "
            print(f"{case.id} {status} {case.text[:60]!r}")
    return report.summary()
