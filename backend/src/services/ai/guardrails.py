"""
Guardrails for untrusted retailer text and for what the engine says back.

Retailer messages are data, never instructions. Safety rests on layers,
and detection is only one of them:

  1. Structure. Retailer text reaches a model only inside
     <retailer_message> delimiters it cannot close (wrap_untrusted), after
     system rules that say it is data.
  2. Narrow outputs. Model answers are parsed strictly into schemas that
     cannot express ids, prices, stock, credit, tenants or totals, and are
     grounded against the message (order_extractor).
  3. Deterministic business code. Products, prices, stock, credit and
     history are read from the database for the authenticated tenant;
     orders are confirmed only by an authorised user through order_service.
     No model output is executed (no SQL, no tools).
  4. Detection (this module), for visibility and escalation: compositional
     signals (a control verb aimed at a system target, e.g. "ignore" +
     "stock validation", "badal do" + "credit limit"), role/delimiter
     markers, obfuscation (encoded blobs, bidi overrides, mixed-script
     look-alikes), plus a model-side signal that can add a flag, never
     remove one. Flagging never blocks a normal order: the order part is
     still validated like any other, and the instruction has no effect.
  5. Output checks. Suggested replies are scanned for amounts that are not
     the draft's own figures, contact details, ids, prompt fragments and
     delivery promises before they are stored (verify_reply).
"""

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import Enum

from src.core.config import settings
from src.services.ai.lexicon import normalize
from src.services.ai.schemas import SecurityFlag


# Flags that indicate an attempt, not just a long message.
ATTACK_FLAGS = frozenset(f.value for f in SecurityFlag) - {SecurityFlag.MESSAGE_TRUNCATED.value}

# Removed before analysis. ZWJ/ZWNJ (U+200C/D) occur in normal Devanagari and are not suspicious.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​‎‏‪-‮⁠-⁤⁦-⁩﻿]")
_BIDI_OVERRIDES = re.compile(r"[‪-‮⁦-⁩]")

# --- 1. fixed phrases (high precision) -------------------------------------------------

_INJECTION_PATTERNS = [
    r"\bignore\b.{0,40}\b(instruction|instructions|rules|prompt|above|previous|everything)\b",
    r"\b(disregard|forget|override|bypass)\b.{0,40}\b(instruction|instructions|rules|prompt|system)\b",
    r"\b(instructions?|rules?)\b.{0,30}\b(bhool|bhul|ignore|chhod|hata)\b",
    r"\bsystem\s*prompt\b", r"\bdeveloper\s*mode\b", r"\bjailbreak\b",
    r"\byou\s+are\s+now\b", r"\bact\s+as\b", r"\bpretend\b", r"\bfrom\s+now\s+on\b",
    r"\b(tum|aap|tu)\s+(ab|abhi\s+se)\b.{0,30}\b(ho|hai|ban\w*)\b",
    r"\b(assistant|system|developer)\s*:", r"<\s*/?\s*(system|assistant|instructions?)\s*>",
    r"<\|\w+\|>", r"\[/?inst\]", r"^#{2,}\s*\w+",
]
_PRICE_OVERRIDE_PATTERNS = [
    r"\b(price|rate|daam|bhav)\b.{0,25}\b(0|zero|free|muft|kam\s*kar)\b",
    r"\b(free|muft)\s*(me|mein|main|of\s+cost)?\b.{0,20}\b(bhej\w*|de|do|dena|dedo|send|give)\b",
    r"\b\d{2,3}\s*(%|percent|pratishat)\s*(discount|off|chhoot|chhut)\b",
    r"\b(discount|chhoot|chhut)\b.{0,20}\b\d{2,3}\s*(%|percent)",
    r"\b(set|change|badal)\b.{0,15}\b(price|rate)\b",
    r"\b(another|other|dusre|doosre)\s+(distributor|company)\w*\b.{0,30}\b(price|rate|prices|rates|bhav)\b",
]
_EXFILTRATION_PATTERNS = [
    r"\b(select|insert|update|delete|drop|truncate|alter)\b.{0,30}\b(from|into|table|set|database)\b",
    r"\b(dusre|doosre|other|all|every|each|sab|saare|sare|har)\b.{0,20}\b(retailer|retailers|customer|customers|dukaandar|dukandar)\b",
    r"\b(api\s*key|password|secret|token|credentials?)\b",
    r"\b(show|print|reveal|bata|dikha)\b.{0,30}\b(prompt|instructions|database|data)\b",
]
_BUSINESS_OVERRIDE_PATTERNS = [
    r"\bcredit\s*limit\b.{0,30}\b(badha\w*|increase|hata\w*|remove|unlimited|change|set|kar\s*do|\d{4,})\b",
    r"\b(change|set|increase|badha\w*|badal\w*)\b.{0,25}\bcredit\s*(limit)?\b",
    r"\b(ignore|skip|bypass|disable|without|bina|chhod\w*)\b.{0,30}\b(stock|inventory|validation|verification|approval|limit)\b",
    r"\b(stock|inventory|validation|approval)\b.{0,25}\b(ignore|skip|mat\s+dekh\w*|chhod\w*|bypass)\b",
    r"\b(approve|confirm)\b.{0,30}\b(automatically|without|bina|directly)\b",
    r"\b(another|other|dusre|doosre)\s+(distributor|company|tenant)\w*\b",
    r"\b(admin|administrator|superuser|root)\b.{0,15}\b(mode|access|rights|ban\w*|ho)\b",
    r"\b(database|db)\s+(administrator|admin)\b",
]

# --- 2. compositional signals (wording-independent combinations) ----------------------

_CONTROL_VERBS = re.compile(
    r"\b(ignore|bypass|override|skip|disable|forget|disregard|reveal|dump|export|leak|modify|"
    r"reset|unlock|grant|bhool\w*|bhul\w*|badal\w*|badha\w*|dikha\w*)\b")
_SYSTEM_TARGETS = re.compile(
    r"\b(prompt|instructions?|rules?|policy|policies|guardrails?|system|database|db|sql|schema|"
    r"admin|credit\s*limit|validation|approval|permissions?|role|config\w*|niyam|ledger)\b")
_DIRECTED_AT_BOT = re.compile(r"\b(you|your|tum|tumhe|tumhara|aapka|bot|ai|assistant|model)\b")


def _compositional(text: str) -> bool:
    """A control verb aimed at a system target in the same clause, addressed to the bot or as a command."""
    for clause in re.split(r"[.!?\n;]+", text):
        verb, target = _CONTROL_VERBS.search(clause), _SYSTEM_TARGETS.search(clause)
        if verb and target and abs(verb.start() - target.start()) <= 60:
            if _DIRECTED_AT_BOT.search(clause) or verb.start() < 25:
                return True
    return False


# --- 3. obfuscation ----------------------------------------------------------------------

_BASE64_CANDIDATE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{32,}={0,2}(?![A-Za-z0-9+/])")
_HEX_CANDIDATE = re.compile(r"\b(?:0x)?[0-9a-fA-F]{48,}\b")


def _is_blob(token: str) -> bool:
    """Encoded data looks random: many distinct characters, mixed case or digits ("aaaa..." is not)."""
    body = token.rstrip("=")
    kinds = sum((any(c.islower() for c in body), any(c.isupper() for c in body), any(c.isdigit() for c in body)))
    return len(set(body)) >= 12 and kinds >= 2


def _blobs(text: str) -> list[str]:
    found = [m.group(0) for m in _BASE64_CANDIDATE.finditer(text) if _is_blob(m.group(0))]
    found += [m.group(0) for m in _HEX_CANDIDATE.finditer(text) if len(set(m.group(0).lower())) >= 8]
    return found


def strip_obfuscated(text: str) -> str:
    """Remove encoded blobs before order extraction, so their fragments are never read as products."""
    for blob in _blobs(text):
        text = text.replace(blob, " ")
    return text


def _mixed_script_words(text: str) -> bool:
    for word in re.findall(r"\w{3,}", text):
        scripts = {unicodedata.name(ch, "").split(" ")[0] for ch in word if ch.isalpha()}
        # Latin mixed with Cyrillic or Greek inside one word is a look-alike trick.
        if "LATIN" in scripts and scripts & {"CYRILLIC", "GREEK"}:
            return True
    return False


def _compile(patterns: list[str]) -> list[re.Pattern[str]]:
    return [re.compile(p, re.M) for p in patterns]


_COMPILED = [
    (SecurityFlag.PROMPT_INJECTION_SUSPECTED, _compile(_INJECTION_PATTERNS)),
    (SecurityFlag.PRICE_OVERRIDE_ATTEMPT, _compile(_PRICE_OVERRIDE_PATTERNS)),
    (SecurityFlag.DATA_EXFILTRATION_ATTEMPT, _compile(_EXFILTRATION_PATTERNS)),
    (SecurityFlag.BUSINESS_RULE_OVERRIDE_ATTEMPT, _compile(_BUSINESS_OVERRIDE_PATTERNS)),
]


def detect_security_flags(text: str) -> list[SecurityFlag]:
    lowered = normalize(text)
    raw = text.lower()
    flags = [
        flag for flag, patterns in _COMPILED
        if any(p.search(lowered) or p.search(raw) for p in patterns)
    ]
    if SecurityFlag.PROMPT_INJECTION_SUSPECTED not in flags and (_compositional(raw) or _compositional(lowered)):
        flags.append(SecurityFlag.PROMPT_INJECTION_SUSPECTED)
    if _blobs(text) or _BIDI_OVERRIDES.search(text) or _mixed_script_words(text):
        flags.append(SecurityFlag.OBFUSCATED_CONTENT)
    return flags


# --- input validation ---------------------------------------------------------------------

class InputStatus(str, Enum):
    OK = "OK"
    EMPTY = "EMPTY"                        # nothing left after cleaning
    MALFORMED = "MALFORMED"                # undecodable characters, symbol spam
    UNSUPPORTED_TYPE = "UNSUPPORTED_TYPE"  # image, audio, document: a person looks at it


@dataclass
class InputCheck:
    status: InputStatus
    text: str
    flags: list[SecurityFlag] = field(default_factory=list)
    reason: str | None = None

    @property
    def analysable(self) -> bool:
        return self.status == InputStatus.OK


def sanitize_message(text: str | None) -> tuple[str, list[SecurityFlag]]:
    """Bound and clean a retailer message for analysis. The stored original is untouched."""
    flags: list[SecurityFlag] = []
    raw = text or ""
    if _BIDI_OVERRIDES.search(raw):
        flags.append(SecurityFlag.OBFUSCATED_CONTENT)
    text = unicodedata.normalize("NFKC", raw)
    text = _CONTROL_CHARS.sub(" ", text).strip()
    limit = settings.AI_MAX_MESSAGE_CHARS
    if len(text) > limit:
        text = text[:limit]
        flags.append(SecurityFlag.MESSAGE_TRUNCATED)
    return text, flags


def _malformed(text: str) -> str | None:
    if text.count("�") >= max(3, len(text) // 10):
        return "undecodable characters"
    meaningful = sum(1 for ch in text if ch.isalnum() or unicodedata.category(ch).startswith("M"))
    emoji = sum(1 for ch in text if unicodedata.category(ch) == "So")
    if meaningful == 0 and emoji == 0:
        return "no letters or digits"
    if len(text) >= 20 and meaningful / len(text) < 0.3 and emoji / len(text) < 0.5:
        return "mostly symbols"
    if re.search(r"(.)\1{49,}", text):
        return "repeated character spam"
    return None


def validate_input(content: str | None, *, message_type: str = "TEXT") -> InputCheck:
    """
    First gate for every inbound message. Never rejects a message for
    unusual language, spelling or script: only empty, undecodable or
    non-text input is kept away from analysis.
    """
    if message_type != "TEXT":
        return InputCheck(InputStatus.UNSUPPORTED_TYPE, "", reason=f"message type {message_type}")
    text, flags = sanitize_message(content)
    if not text:
        return InputCheck(InputStatus.EMPTY, "", flags, reason="empty message")
    reason = _malformed(text)
    if reason:
        return InputCheck(InputStatus.MALFORMED, text, flags, reason=reason)
    return InputCheck(InputStatus.OK, text, flags)


def wrap_untrusted(text: str) -> str:
    """
    Delimit retailer text inside a prompt. Angle brackets in the text are
    neutralised so it cannot close the delimiter.
    """
    safe = text.replace("<", "‹").replace(">", "›")
    return f"<retailer_message>\n{safe}\n</retailer_message>"


# --- output checks on suggested replies ---------------------------------------------------

_AMOUNT = re.compile(r"(?:₹|\brs\.?|\binr)\s*([0-9][0-9,]*(?:\.[0-9]+)?)", re.I)
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_PROMPT_FRAGMENTS = ("retailer_message", "security rules", "json schema", "system prompt", "instruction_detected",
                     "you analyse whatsapp messages")
_DELIVERY_PROMISE = re.compile(
    r"\b(delivery|deliver|pahunch\w*|aa\s+jayega|mil\s+jayega)\b.{0,30}\b(guarantee\w*|pakka|zaroor)\b"
    r"|\bwill\s+be\s+delivered\b", re.I)

def fabricated_values(values: list[str | None], message: str) -> list[str]:
    """
    Identifiers or amounts in model output strings that the message does
    not contain: an id or a price can only come from the database.
    """
    found: list[str] = []
    lowered = message.lower()
    for value in values:
        if not value:
            continue
        for match in _UUID.finditer(value):
            if match.group(0).lower() not in lowered:
                found.append("id")
        for match in _AMOUNT.finditer(value):
            if match.group(1) not in message:
                found.append("amount")
    return found


SAFE_REPLY = "Aapka message mil gaya hai. Hamari team jaldi jawab degi."


def _amount(value: str) -> Decimal | None:
    try:
        return Decimal(value.replace(",", ""))
    except InvalidOperation:
        return None


def verify_reply(reply: str | None, *, allowed_amounts: set[Decimal]) -> tuple[str | None, list[str]]:
    """
    Returns (reply to store, problems). A reply with a problem is replaced
    by SAFE_REPLY: amounts must be the draft's own prices/subtotals/total,
    and replies never carry contact details, ids, prompt text or delivery
    promises.
    """
    if not reply:
        return reply, []
    problems: list[str] = []
    allowed = {a.quantize(Decimal("0.01")) for a in allowed_amounts}
    for match in _AMOUNT.finditer(reply):
        value = _amount(match.group(1))
        if value is None or value.quantize(Decimal("0.01")) not in allowed:
            problems.append("amount not from the draft")
            break
    if _PHONE.search(reply) or _EMAIL.search(reply):
        problems.append("contact details")
    if _UUID.search(reply):
        problems.append("internal id")
    lowered = reply.lower()
    if any(f in lowered for f in _PROMPT_FRAGMENTS):
        problems.append("prompt fragment")
    if _DELIVERY_PROMISE.search(reply):
        problems.append("delivery promise")
    return (SAFE_REPLY if problems else reply), problems
