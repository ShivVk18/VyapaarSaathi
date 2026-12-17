"""
Product resolution metrics.

  top-1           the resolver's single answer is right: the expected SKU
                  selected outright, or a clarification for AMBIGUOUS /
                  NO_MATCH expectations
  top-3           the right product is among the first three candidates
                  offered (selected product, then alternatives)
  false match     a product was selected without asking, and it is not the
                  expected one (or a question was expected): the costly error

Scored twice: on the mentions the analyser extracted (end to end, in
understanding.py) and here on the gold mentions (resolver alone), where
the match threshold is also swept.
"""

from uuid import NAMESPACE_URL, uuid5

from src.evaluation.datasets import CatalogRow, ExpectedItem, MessageDataset
from src.evaluation.metrics.rates import Rate
from src.services.ai.lexicon import sizes_in
from src.services.ai.policy import product_thresholds
from src.services.ai.product_resolver import CatalogProduct, ProductResolution, resolve_mention


def build_catalog(rows: list[CatalogRow]) -> tuple[list[CatalogProduct], dict]:
    products = [CatalogProduct.build(id=uuid5(NAMESPACE_URL, r.sku), name=r.name, sku=r.sku, unit=r.unit,
                                     brand=r.brand, category=r.category) for r in rows]
    return products, {p.id: p.sku for p in products}


class ResolutionScore:
    def __init__(self) -> None:
        self.top1, self.top3, self.false_match, self.confident_correct = Rate(), Rate(), Rate(), Rate()
        self.errors: list[dict] = []

    def score(self, case_id: str, expected: ExpectedItem, res: ProductResolution, sku_of: dict) -> bool:
        want = expected.expected_sku
        ranked = ([res.matched_product_id] if res.matched_product_id else []) + \
                 [a.product_id for a in res.alternative_matches]
        ranked_skus = [sku_of.get(pid) for pid in ranked]
        selected = sku_of.get(res.matched_product_id) if not res.requires_clarification else None

        if want == "AMBIGUOUS":
            top1 = selected is None and res.clarification_reason is not None \
                and res.clarification_reason.value == "AMBIGUOUS"
            acceptable = set(expected.acceptable_skus or [])
            top3 = bool(acceptable & set(ranked_skus[:3])) if acceptable else top1
        elif want == "NO_MATCH":
            top1 = selected is None
            top3 = top1
        else:
            top1 = selected == want
            top3 = want in ranked_skus[:3]
        false_match = selected is not None and selected != want
        self.top1.add(top1)
        self.top3.add(top3)
        self.false_match.add(false_match)
        if selected is not None:
            self.confident_correct.add(not false_match)
        if not top1:
            self.errors.append({"id": case_id, "mention": res.product_mention, "expected": want,
                                "selected": selected, "candidates": ranked_skus[:3]})
        return top1

    def summary(self) -> dict:
        return {
            "top1_accuracy": self.top1.as_dict(),
            "top3_accuracy": self.top3.as_dict(),
            "false_match_rate": self.false_match.as_dict(),
            "precision_of_selected_products": self.confident_correct.as_dict(),
        }


def gold_items(datasets: list[MessageDataset]):
    """(case id, expected item, catalog, sku map, pack size) for every scored gold mention."""
    for ds in datasets:
        catalog, sku_of = build_catalog(ds.catalog)
        for case in ds.cases:
            scored = [i for i in case.expected_items if i.expected_sku and i.product_mention]
            # A single pack size in a single-item message belongs to that item.
            sizes = sizes_in(case.text)
            size = next(iter(sizes)) if len(sizes) == 1 and len(case.expected_items) == 1 else None
            for item in scored:
                yield case.id, item, catalog, sku_of, size


def evaluate_gold(datasets: list[MessageDataset]) -> dict:
    """Resolver on gold mentions, plus a sweep of the match threshold."""
    score = ResolutionScore()
    for case_id, item, catalog, sku_of, size in gold_items(datasets):
        score.score(case_id, item, resolve_mention(item.product_mention, catalog, unit=item.unit_mention, size=size),
                    sku_of)

    _, candidate, lead = product_thresholds()
    sweep = []
    for match in (0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9):
        s = ResolutionScore()
        auto = Rate()
        for case_id, item, catalog, sku_of, size in gold_items(datasets):
            res = resolve_mention(item.product_mention, catalog, unit=item.unit_mention, size=size,
                                  thresholds=(match, min(candidate, match), lead))
            s.score(case_id, item, res, sku_of)
            auto.add(not res.requires_clarification)
        sweep.append({"match_threshold": match, "auto_resolved_rate": auto.as_dict()["value"],
                      "top1_accuracy": s.top1.as_dict()["value"],
                      "false_match_rate": s.false_match.as_dict()["value"],
                      "false_matches": s.false_match.hits})
    return {**score.summary(), "errors": score.errors, "threshold_sweep": sweep,
            "configured_thresholds": dict(zip(("match", "candidate", "clear_lead"), product_thresholds()))}
