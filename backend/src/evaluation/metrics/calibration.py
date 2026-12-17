"""
Confidence analysis. Confidence values are heuristic, so instead of
assuming calibration we measure, per threshold, how accurate the
predictions above and below it are and how many messages each side gets.
"""


def confidence_buckets(samples: list[tuple[float, bool]]) -> list[dict]:
    """Accuracy per distinct confidence value (the rule engine emits fixed tiers)."""
    by_value: dict[float, list[bool]] = {}
    for confidence, correct in samples:
        by_value.setdefault(round(confidence, 3), []).append(correct)
    return [
        {"confidence": value, "n": len(results), "accuracy": round(sum(results) / len(results), 4)}
        for value, results in sorted(by_value.items())
    ]


def threshold_sweep(samples: list[tuple[float, bool]], thresholds: list[float]) -> list[dict]:
    rows = []
    for t in thresholds:
        above = [ok for c, ok in samples if c >= t]
        below = [ok for c, ok in samples if c < t]
        rows.append({
            "threshold": t,
            "coverage": round(len(above) / len(samples), 4) if samples else None,
            "accuracy_at_or_above": round(sum(above) / len(above), 4) if above else None,
            "accuracy_below": round(sum(below) / len(below), 4) if below else None,
            "n_above": len(above), "n_below": len(below),
        })
    return rows


def recommend_threshold(rows: list[dict], *, min_accuracy: float) -> float | None:
    """Lowest threshold whose accepted predictions reach `min_accuracy` (max coverage at that quality)."""
    ok = [r for r in rows if r["accuracy_at_or_above"] is not None and r["accuracy_at_or_above"] >= min_accuracy]
    return min((r["threshold"] for r in ok), default=None)
