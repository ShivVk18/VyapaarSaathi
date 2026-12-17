"""
Structured order extraction: LLM when configured, rule engine otherwise.

LLM output is grounded against the message before use. Anything the
message does not literally contain is removed, never guessed:
  - an item whose product words do not appear in the message is replaced
    by the rule engine's matching item, or dropped;
  - a quantity that is not a number in the message becomes None
    (so the retailer is asked);
  - a unit or size not in the message becomes None.
Clarification needs are then derived deterministically.
"""

from datetime import datetime
from decimal import Decimal
from difflib import SequenceMatcher

from src.services.ai.base import LLMError, LLMOutputError, StructuredLLM
from src.services.ai.guardrails import detect_security_flags, fabricated_values, wrap_untrusted
from src.services.ai.lexicon import FILLER_WORDS, canonical_unit, normalize, parse_size, unit_mention_form
from src.services.ai.prompts import EXTRACTION_SYSTEM_PROMPT, LLMExtractionOutput, LLMItem, extraction_user_prompt
from src.services.ai.rules import (
    RuleAnalysis,
    TextEvidence,
    analyze,
    derive_clarifications,
    evidence,
    keep_items,
    plain_decimal,
)
from src.services.ai.schemas import (
    AnalysisSource,
    ExtractedItem,
    Intent,
    IntentResult,
    OrderExtraction,
    OrderReference,
    PricingReference,
    PricingReferenceType,
)


def _word_present(word: str, message_words: list[str]) -> bool:
    return any(
        word == w or (len(word) >= 3 and SequenceMatcher(None, word, w).ratio() >= 0.8)
        for w in message_words
    )


def mention_grounded(mention: str, ev: TextEvidence) -> bool:
    words = [w for w in normalize(mention).split() if w not in FILLER_WORDS]
    if not words:
        return False
    joined = "".join(ev.words)
    return all(_word_present(w, ev.words) or (len(w) >= 3 and w in joined) for w in words)


def _ground_quantity(value: float | None, ev: TextEvidence) -> Decimal | None:
    if value is None:
        return None
    quantity = plain_decimal(Decimal(str(value)))
    return quantity if quantity in ev.numbers and quantity > 0 else None


def ground_item(item: LLMItem, ev: TextEvidence, rule_items: list[ExtractedItem]) -> tuple[ExtractedItem | None, str | None]:
    """Returns (grounded item or None, note about what was changed)."""
    note = None
    mention = item.product_mention
    quantity = _ground_quantity(item.quantity, ev)
    if mention and not mention_grounded(mention, ev):
        # e.g. the model translated "tel" to "oil": use the rule item with the same quantity.
        substitute = next((r for r in rule_items if r.product_mention and r.quantity == quantity and quantity), None)
        if substitute is None:
            return None, f"dropped item not found in message: {mention[:60]!r}"
        mention, note = substitute.product_mention, "replaced ungrounded mention with the message's words"
    if item.quantity is not None and quantity is None:
        note = f"quantity {item.quantity} not in message; set to unknown"

    unit = canonical_unit(item.unit_mention)
    unit_mention = None
    if item.unit_mention and unit in ev.units:
        unit_mention = unit_mention_form(normalize(item.unit_mention))
    size = parse_size(normalize(item.size_mention or "").replace(" ", "")) if item.size_mention else None
    from_quantity = _ground_quantity(item.from_quantity, ev)
    if not mention and quantity is None:
        return None, "dropped empty item"
    return ExtractedItem(
        product_mention=mention,
        quantity=quantity,
        unit_mention=unit_mention,
        size_mention=size if size in ev.sizes else None,
        operation=item.operation,
        from_quantity=from_quantity,
    ), note


class OrderExtractionService:
    def __init__(self, llm: StructuredLLM | None) -> None:
        self.llm = llm

    def extract(
        self,
        text: str,
        intent: IntentResult,
        *,
        draft_lines: list[str] | None = None,
        now: datetime | None = None,
        rules: RuleAnalysis | None = None,
    ) -> tuple[OrderExtraction, AnalysisSource, str | None, list[str]]:
        """Returns (extraction, source, fallback_reason, grounding_notes)."""
        rules = rules or analyze(text, now=now)
        if self.llm is None:
            return self._with_intent(rules.extraction, intent), AnalysisSource.RULES, None, []
        try:
            out = self.llm.generate(
                LLMExtractionOutput,
                system=EXTRACTION_SYSTEM_PROMPT,
                user=extraction_user_prompt(wrap_untrusted(text), draft_lines),
                task="extract",
                check=lambda out: self._check(out, text, rules),
            )
        except LLMError as exc:
            return (self._with_intent(rules.extraction, intent), AnalysisSource.RULES,
                    f"llm_failed: {type(exc).__name__}", [])
        extraction, notes = self._ground(out, text, intent, rules)
        return extraction, AnalysisSource.LLM, None, notes

    @staticmethod
    def _check(out: LLMExtractionOutput, text: str, rules: RuleAnalysis) -> None:
        """Reject answers that are well-formed but invented (they count as invalid output)."""
        fabricated = fabricated_values(
            [v for i in out.items for v in (i.product_mention, i.unit_mention, i.size_mention)]
            + [out.notes, out.delivery_date_mention], text)
        if fabricated:
            raise LLMOutputError(f"fabricated {fabricated[0]} in model output")
        if out.items:
            ev = evidence(text)
            if all(ground_item(item, ev, rules.extraction.items)[0] is None for item in out.items):
                raise LLMOutputError("no extracted item is grounded in the message")

    @staticmethod
    def _with_intent(extraction: OrderExtraction, intent: IntentResult) -> OrderExtraction:
        if extraction.intent == intent.intent:
            return extraction
        items = keep_items(intent.intent, extraction.items, extraction.confirmation)
        return extraction.model_copy(update={
            "intent": intent.intent, "items": items,
            "clarifications_needed": derive_clarifications(intent.intent, items),
        })

    @staticmethod
    def _ground(out: LLMExtractionOutput, text: str, intent: IntentResult,
                rules: RuleAnalysis) -> tuple[OrderExtraction, list[str]]:
        ev = evidence(text)
        notes: list[str] = []
        items: list[ExtractedItem] = []
        for raw in out.items:
            item, note = ground_item(raw, ev, rules.extraction.items)
            if note:
                notes.append(note)
            if item:
                items.append(item)
        if intent.intent not in (Intent.ORDER, Intent.REPEAT_ORDER):
            items = keep_items(intent.intent, items, ev.confirmation)

        pricing = None
        if out.uses_previous_rate and rules.extraction.pricing_reference is None:
            pricing = PricingReference(type=PricingReferenceType.PREVIOUS_RATE)
        else:
            pricing = rules.extraction.pricing_reference  # stated prices are parsed deterministically
        order_reference = rules.extraction.order_reference
        if out.repeat_last_order and order_reference is None:
            order_reference = OrderReference(day_hint=out.repeat_day_hint)
        # yes/no only from short replies or when the rules agree
        confirmation = ev.confirmation or (out.confirmation if len(ev.words) <= 6 else None)
        return OrderExtraction(
            intent=intent.intent,
            items=items,
            pricing_reference=pricing,
            order_reference=order_reference,
            # Dates are resolved deterministically; the model's mention is informational.
            delivery_date=rules.extraction.delivery_date,
            delivery_date_mention=rules.extraction.delivery_date_mention or out.delivery_date_mention,
            notes=out.notes,
            confirmation=confirmation,
            clarifications_needed=derive_clarifications(intent.intent, items),
            security_flags=detect_security_flags(text),
        ), notes
