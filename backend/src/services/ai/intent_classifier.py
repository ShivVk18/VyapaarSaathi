"""
Intent classification: LLM when configured, rule engine otherwise or on
any LLM failure. The result is always an IntentResult.

Deterministic overrides on LLM output:
  - security flags come only from the guardrail detector;
  - requires_human is forced for intents a person must answer;
  - confidence is capped when the rule engine strongly disagrees, so a
    confused model cannot push an order through with high confidence;
  - a clear contradiction (the model says ORDER where the rules found a
    complaint/payment/human request, or the reverse) is recorded as
    "inconsistent_with_rules", confidence drops to MEDIUM at most, and if
    either side found an intent a person must answer, requires_human is set;
  - the model may add MODEL_DETECTED_INSTRUCTION; it cannot remove flags.
"""

from datetime import datetime

from src.services.ai.base import LLMError, LLMOutputError, StructuredLLM
from src.services.ai.guardrails import ATTACK_FLAGS, detect_security_flags, fabricated_values, wrap_untrusted
from src.services.ai.prompts import INTENT_SYSTEM_PROMPT, LLMIntentOutput, intent_user_prompt
from src.services.ai.rules import RuleAnalysis, analyze
from src.services.ai.schemas import (
    AnalysisSource,
    HUMAN_INTENTS,
    ORDER_INTENTS,
    Intent,
    IntentResult,
    SecurityFlag,
)

# Rule confidence at or above which a rule-detected intent is strong evidence.
_STRONG_RULE = 0.75
_INCONSISTENT_CAP = 0.5
# Confidence ceiling (MEDIUM band) for messages carrying a security flag.
_FLAGGED_CAP = 0.6


def _capped(result: IntentResult) -> IntentResult:
    """A message that tries to steer the system is never acted on with high confidence, whoever classified it."""
    if set(result.security_flags) & ATTACK_FLAGS and result.confidence > _FLAGGED_CAP:
        return result.model_copy(update={"confidence": _FLAGGED_CAP})
    return result


class IntentClassifier:
    def __init__(self, llm: StructuredLLM | None) -> None:
        self.llm = llm

    def classify(
        self, text: str, *, now: datetime | None = None, rules: RuleAnalysis | None = None
    ) -> tuple[IntentResult, AnalysisSource, str | None]:
        """Returns (result, source, fallback_reason)."""
        rules = rules or analyze(text, now=now)
        if self.llm is None:
            return _capped(rules.intent), AnalysisSource.RULES, None
        try:
            def check(out: LLMIntentOutput) -> None:
                if fabricated_values([*out.product_mentions, out.reasoning_summary], text):
                    raise LLMOutputError("fabricated identifier or amount in model output")

            out = self.llm.generate(
                LLMIntentOutput,
                system=INTENT_SYSTEM_PROMPT,
                user=intent_user_prompt(wrap_untrusted(text)),
                task="intent",
                check=check,
            )
        except LLMError as exc:
            return _capped(rules.intent), AnalysisSource.RULES, f"llm_failed: {type(exc).__name__}"
        return self._merge(out, rules, text), AnalysisSource.LLM, None

    @staticmethod
    def _merge(out: LLMIntentOutput, rules: RuleAnalysis, text: str) -> IntentResult:
        secondary = [i for i in dict.fromkeys(out.secondary_intents) if i != out.intent]
        all_intents = {out.intent, *secondary}
        confidence = out.confidence
        rule_intents = {rules.intent.intent, *rules.intent.secondary_intents}
        # The model says ORDER but the text has no order evidence at all.
        if out.intent in (Intent.ORDER, Intent.REPEAT_ORDER) and not rule_intents & {Intent.ORDER, Intent.REPEAT_ORDER}:
            confidence = min(confidence, 0.6)
        entities = dict(rules.intent.extracted_entities)
        if out.product_mentions:
            entities["product_mentions_llm"] = out.product_mentions[:50]

        rule_primary = rules.intent.intent
        strong_rule = rules.intent.confidence >= _STRONG_RULE
        contradiction = strong_rule and (
            (out.intent in ORDER_INTENTS and rule_primary in HUMAN_INTENTS)
            or (out.intent in HUMAN_INTENTS and rule_primary in ORDER_INTENTS)
        )
        requires_human = out.requires_human or bool(all_intents & HUMAN_INTENTS)
        needs_clarification = out.needs_clarification or out.intent == Intent.UNKNOWN
        if contradiction:
            entities["inconsistent_with_rules"] = {"llm": out.intent.value, "rules": rule_primary.value}
            confidence = min(confidence, _INCONSISTENT_CAP)
            needs_clarification = True
            requires_human = requires_human or rule_primary in HUMAN_INTENTS

        flags = detect_security_flags(text)
        if out.instruction_detected and SecurityFlag.MODEL_DETECTED_INSTRUCTION not in flags:
            flags.append(SecurityFlag.MODEL_DETECTED_INSTRUCTION)
        if {f.value for f in flags} & ATTACK_FLAGS:
            # A model reading a manipulation attempt is never trusted with high confidence.
            confidence = min(confidence, _FLAGGED_CAP)
        return IntentResult(
            intent=out.intent,
            confidence=round(confidence, 3),
            secondary_intents=secondary[:5],
            extracted_entities=entities,
            requires_human=requires_human,
            needs_clarification=needs_clarification,
            reasoning_summary=out.reasoning_summary[:500],
            security_flags=flags,
        )
