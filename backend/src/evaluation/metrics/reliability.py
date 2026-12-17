"""Latency percentiles, LLM call reliability and optional cost."""

from src.core.config import settings


def percentiles(values: list[float]) -> dict:
    if not values:
        return {"p50": None, "p95": None, "max": None, "n": 0}
    ordered = sorted(values)

    def pick(q: float) -> float:
        index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
        return round(ordered[index], 2)

    return {"p50": pick(0.5), "p95": pick(0.95), "max": round(ordered[-1], 2), "n": len(ordered)}


def llm_reliability(calls: list[dict]) -> dict:
    """From tracing.CallRecord dicts: failure, invalid-output and retry rates, tokens, cost."""
    n = len(calls)
    attempts = sum(c["attempts"] for c in calls)
    tokens_in = [c["input_tokens"] for c in calls if c.get("input_tokens") is not None]
    tokens_out = [c["output_tokens"] for c in calls if c.get("output_tokens") is not None]
    cost = None
    if tokens_in and tokens_out and settings.AI_LLM_COST_PER_1K_INPUT_TOKENS is not None \
            and settings.AI_LLM_COST_PER_1K_OUTPUT_TOKENS is not None:
        cost = (sum(tokens_in) / 1000 * settings.AI_LLM_COST_PER_1K_INPUT_TOKENS
                + sum(tokens_out) / 1000 * settings.AI_LLM_COST_PER_1K_OUTPUT_TOKENS)
    outcomes: dict[str, int] = {}
    for c in calls:
        outcomes[c["outcome"]] = outcomes.get(c["outcome"], 0) + 1
    return {
        "calls": n,
        "attempts": attempts,
        "outcomes": outcomes,
        "model_failure_rate": round(sum(1 for c in calls if c["outcome"] != "ok") / n, 4) if n else None,
        "invalid_structured_output_rate": round(sum(c["invalid_outputs"] for c in calls) / attempts, 4) if attempts else None,
        "retry_rate": round(sum(c["retries"] for c in calls) / n, 4) if n else None,
        "call_latency_ms": percentiles([c["latency_ms"] for c in calls]),
        "input_tokens": sum(tokens_in) if tokens_in else None,
        "output_tokens": sum(tokens_out) if tokens_out else None,
        "total_cost": round(cost, 6) if cost is not None else None,
        "cost_note": None if cost is not None else
        "not computed: provider reported no usage, or AI_LLM_COST_PER_1K_* is not set",
    }
