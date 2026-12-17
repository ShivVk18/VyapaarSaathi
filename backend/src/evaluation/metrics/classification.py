"""Multi-class classification metrics: accuracy, per-class precision/recall/F1, confusion matrix."""

from collections import Counter, defaultdict


def classification_report(pairs: list[tuple[str, str]]) -> dict:
    """`pairs` are (expected, predicted) labels."""
    labels = sorted({label for pair in pairs for label in pair})
    confusion: dict[str, Counter] = defaultdict(Counter)
    for expected, predicted in pairs:
        confusion[expected][predicted] += 1
    per_class = {}
    for label in labels:
        tp = confusion[label][label]
        fp = sum(confusion[other][label] for other in labels if other != label)
        fn = sum(confusion[label][other] for other in labels if other != label)
        precision = tp / (tp + fp) if tp + fp else None
        recall = tp / (tp + fn) if tp + fn else None
        f1 = (2 * precision * recall / (precision + recall)
              if precision is not None and recall is not None and precision + recall else
              (0.0 if precision is not None and recall is not None else None))
        per_class[label] = {
            "precision": _r(precision), "recall": _r(recall), "f1": _r(f1),
            "support": sum(confusion[label].values()),
        }
    supported = [v for v in per_class.values() if v["support"]]
    f1s = [v["f1"] for v in supported if v["f1"] is not None]
    correct = sum(confusion[label][label] for label in labels)
    return {
        "accuracy": _r(correct / len(pairs)) if pairs else None,
        "correct": correct,
        "total": len(pairs),
        "macro_f1": _r(sum(f1s) / len(f1s)) if f1s else None,
        "weighted_f1": _r(sum(v["f1"] * v["support"] for v in supported if v["f1"] is not None)
                          / sum(v["support"] for v in supported)) if supported else None,
        "per_class": per_class,
        "confusion_matrix": {e: dict(sorted(row.items())) for e, row in sorted(confusion.items())},
    }


def _r(value: float | None) -> float | None:
    return None if value is None else round(value, 4)
