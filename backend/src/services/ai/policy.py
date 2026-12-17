"""
Confidence policy. Intent and product matching have separate thresholds
(settings AI_INTENT_* and AI_PRODUCT_*).

Confidence values are heuristic scores, not calibrated probabilities:
the rule engine emits fixed tiers (0.85 complete order, 0.55 incomplete,
0.2 nothing recognised ...), the LLM's self-reported number is capped by
the merge rules, and product scores are string-similarity based. The
thresholds were chosen from the evaluation sweep (evaluation/README.md),
which measures accuracy above and below each candidate threshold.

Intent bands:
  HIGH    proceed to deterministic validation;
  MEDIUM  proceed only when the message has concrete order content
          (an item, a correction, a yes/no to an open question); otherwise
          ask the retailer what they want;
  LOW     ask the retailer to rephrase; repeated misunderstanding escalates
          to a human (see escalation).
Whatever the band, nothing is ordered without deterministic validation and
the retailer's explicit confirmation of the exact draft version.
"""

from enum import Enum

from src.core.config import settings


class Band(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


def intent_band(confidence: float) -> Band:
    if confidence >= settings.AI_INTENT_HIGH_CONFIDENCE:
        return Band.HIGH
    if confidence >= settings.AI_INTENT_LOW_CONFIDENCE:
        return Band.MEDIUM
    return Band.LOW


def product_thresholds() -> tuple[float, float, float]:
    """(match, candidate, clear lead) for product resolution."""
    return (settings.AI_PRODUCT_MATCH_THRESHOLD, settings.AI_PRODUCT_CANDIDATE_THRESHOLD,
            settings.AI_PRODUCT_CLEAR_LEAD)
