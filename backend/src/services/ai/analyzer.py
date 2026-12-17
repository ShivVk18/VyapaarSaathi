"""
Message understanding facade: validate input, classify, extract.

Pure computation plus (optional) LLM calls. It takes no database session,
so it cannot run inside a transaction or touch business data.

Input that is empty, malformed or not text never reaches a model: the
result is UNKNOWN with input_status set, and the pipeline asks the
retailer to rephrase or hands the message to a person.
"""

from datetime import datetime

from src.services.ai.base import LLMConfigurationError, StructuredLLM
from src.services.ai.guardrails import InputStatus, detect_security_flags, validate_input
from src.services.ai.intent_classifier import IntentClassifier
from src.services.ai.order_extractor import OrderExtractionService
from src.services.ai.prompts import PROMPT_VERSION
from src.services.ai.rules import analyze
from src.services.ai.schemas import AnalysisSource, Intent, IntentResult, MessageUnderstanding
from src.services.ai.tracing import Trace, collect_calls, summarize_calls


# Intents for which order details are extracted. Yes/no replies are
# extracted too (they answer the draft's open question).
_EXTRACT_FOR = {Intent.ORDER, Intent.REPEAT_ORDER, Intent.CANCEL_ORDER, Intent.UNKNOWN}


class MessageAnalyzer:
    def __init__(self, llm: StructuredLLM | None) -> None:
        self.llm = llm
        self.classifier = IntentClassifier(llm)
        self.extractor = OrderExtractionService(llm)

    def understand(
        self,
        text: str | None,
        *,
        draft_lines: list[str] | None = None,
        now: datetime | None = None,
        message_type: str = "TEXT",
    ) -> MessageUnderstanding:
        trace = Trace()
        with trace.stage("input_validation") as stage:
            check = validate_input(text, message_type=message_type)
            stage["outcome"] = check.status.value
        if not check.analysable:
            flags = [*check.flags, *(detect_security_flags(check.text) if check.text else [])]
            return MessageUnderstanding(
                intent=IntentResult(intent=Intent.UNKNOWN, confidence=0.0, needs_clarification=True,
                                    requires_human=check.status == InputStatus.UNSUPPORTED_TYPE,
                                    reasoning_summary=f"input {check.status.value}: {check.reason}",
                                    security_flags=list(dict.fromkeys(flags))),
                extraction=None, source=AnalysisSource.RULES,
                provider=self.llm.name if self.llm else None, model=self.llm.model if self.llm else None,
                input_status=check.status.value, input_reason=check.reason,
                prompt_version=PROMPT_VERSION if self.llm else None, stages=trace.stages,
            )

        clean = check.text
        with collect_calls() as calls:
            with trace.stage("rules"):
                rules = analyze(clean, now=now)
            with trace.stage("intent") as stage:
                intent, intent_source, intent_fallback = self.classifier.classify(clean, now=now, rules=rules)
                stage.update(source=intent_source.value, intent=intent.intent.value, fallback=intent_fallback)
            extraction = None
            extract_source, extract_fallback, notes = intent_source, None, []
            if intent.intent in _EXTRACT_FOR or any(i in _EXTRACT_FOR for i in intent.secondary_intents):
                with trace.stage("extraction") as stage:
                    extraction, extract_source, extract_fallback, notes = self.extractor.extract(
                        clean, intent, draft_lines=draft_lines, now=now, rules=rules
                    )
                    stage.update(source=extract_source.value, items=len(extraction.items),
                                 fallback=extract_fallback, grounding_notes=len(notes))

        if check.flags:
            intent = intent.model_copy(update={"security_flags": list(dict.fromkeys([*check.flags, *intent.security_flags]))})
            if extraction:
                extraction = extraction.model_copy(update={
                    "security_flags": list(dict.fromkeys([*check.flags, *extraction.security_flags]))})
        if notes:
            intent = intent.model_copy(update={
                "extracted_entities": {**intent.extracted_entities, "grounding_notes": notes[:10]},
            })

        fallback_reason = intent_fallback or extract_fallback
        used_llm = self.llm is not None
        source = AnalysisSource.LLM if used_llm and not fallback_reason else AnalysisSource.RULES
        return MessageUnderstanding(
            intent=intent,
            extraction=extraction,
            source=source if intent_source == extract_source else AnalysisSource.RULES,
            used_fallback=used_llm and fallback_reason is not None,
            fallback_reason=fallback_reason,
            provider=self.llm.name if self.llm else None,
            model=self.llm.model if self.llm else None,
            structured_output_invalid=any(c.outcome == "invalid_output" for c in calls),
            prompt_version=PROMPT_VERSION if used_llm else None,
            stages=trace.stages,
            llm_usage=summarize_calls(calls) if calls else None,
        )


def get_analyzer() -> MessageAnalyzer:
    from src.services.ai.providers import get_llm

    try:
        llm = get_llm()
    except LLMConfigurationError:
        # Misconfigured provider: run on rules rather than fail every message.
        llm = None
    return MessageAnalyzer(llm)
