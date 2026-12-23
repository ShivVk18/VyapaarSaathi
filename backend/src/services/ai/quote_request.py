"""
Deterministic reading of quotation requests and of replies to a quotation.

The rule engine treats "10 peti Coke ka rate batao" as a price question and
drops its quantities. Here the same item extraction runs on the message with
the question words removed, so quantities and products are still only ever
taken from the retailer's own words, whichever model classified the message.
"""

import re
from enum import Enum

from src.services.ai.lexicon import normalize
from src.services.ai.rules import _extract_items, original_forms
from src.services.ai.schemas import Confirmation, ExtractedItem, Intent, ItemOperation, MessageUnderstanding


# The retailer asks for a quotation in so many words.
_EXPLICIT = re.compile(r"\b(quotation|quotations|quote|quotes|kotation|kotesan|estimate|rate\s*list)\b|कोटेशन|कोटेसन|एस्टीमेट", re.I)
# Words of the question itself, removed before items are extracted.
_QUESTION_WORDS = re.compile(
    # Devanagari vowel signs are not \w, so the word boundary names the block.
    r"(?<![\w\u0900-\u097F])(batao|btao|btado|bta\s+do|btaiye|bata\s+do|bata\s+dijiye|bata\s+dena|bataiye|bataye|batayein|bataen|bata|batana|padega|padegi|parega|lagega|lagenge|"
    r"what|whats|what's|is|are|the|give|me|tell|kya|kitna|kitne|kitni|kitne\s+ka|quotation|quotations|quote|quotes|kotation|"
    r"estimate|chahiye|chaiye|rates?|price|prices|daam|bhav|bhaav|kimat|keemat|ka|ki|ke|hoga|hogi|doge|denge|dega|total|for|of|"
    r"बताओ|बताइए|बताइये|बताएं|बताना|बता|दो|दीजिए|पड़ेगा|लगेगा|क्या|कितना|कितने|कितनी|कोटेशन|रेट|दाम|भाव|कीमत|का|की|के|चाहिए|होगा|कुल)(?![\w\u0900-\u097F])",
    re.I)
_PRICE_WORD = re.compile(r"\b(rate|rates|price|prices|daam|bhav|bhaav|kimat|keemat|kitne\s+(ka|ki|ke|mein|me)|kitna\s+(padega|lagega))\b", re.I)
_ADDITION = re.compile(r"^\s*(aur|and|और|plus)\b|\b(bhi|also|saath\s+mein)\b|भी", re.I)


class QuoteReply(str, Enum):
    ACCEPT = "ACCEPT"
    REJECT = "REJECT"
    NEGOTIATE = "NEGOTIATE"   # a person decides about prices
    LATER = "LATER"


def is_explicit(text: str) -> bool:
    return bool(_EXPLICIT.search(text))


def is_addition(text: str) -> bool:
    """"aur 2 peti Sprite ka bhi rate batao": extends the open quotation."""
    return bool(_ADDITION.search(text))


def requested_items(text: str, u: MessageUnderstanding) -> list[ExtractedItem]:
    """Items to quote, or [] if the message is not a quotation request."""
    explicit = is_explicit(text)
    intent = u.intent.intent
    if not (intent == Intent.PRICE_ENQUIRY
            or (intent == Intent.UNKNOWN and _PRICE_WORD.search(normalize(text)))
            or (explicit and intent in (Intent.ORDER, Intent.PRODUCT_ENQUIRY, Intent.STOCK_ENQUIRY, Intent.UNKNOWN))):
        return []
    cleaned = _QUESTION_WORDS.sub(" ", text).replace("?", " ")
    items = [i for i in _extract_items(cleaned, original_forms(cleaned))
             if i.product_mention and i.operation == ItemOperation.ADD]
    if not any(i.quantity for i in items):
        return []
    # "1 carton Maggi ka rate?" asks for the unit rate; the enquiry answer gives it.
    if not explicit and all(i.quantity in (None, 1) for i in items):
        return []
    return items


_NEGOTIATE = re.compile(
    r"\b(mehnga|mehenga|mahnga|mahanga|mehngi|costly|expensive|discount|kam\s+kar|kam\s+karo|rate\s+kam|thoda\s+kam|sasta|"
    r"best\s+price|last\s+price|final\s+rate)\b|\b(rate|price|daam|bhav)\b.{0,12}\b(zyada|jyada|high)\b", re.I)
_REJECT = re.compile(
    r"\b(nahi|nahin|nai|na)\s+(chahiye|chaiye|lena|lenge|mangta|karna|karwana)\b|\b(cancel|rehne\s+do|rahne\s+do|reject|not\s+interested|"
    r"don'?t\s+want|no\s+thanks)\b", re.I)
_LATER = re.compile(
    r"\b(baad\s+(mein|me|main)|abhi\s+(nahi|nahin|nai)|later|kal\s+(bataunga|batata|batate|batayenge|dekhte|bolta|bolunga)|"
    r"soch\s*(kar|ke)|sochta|sochte|sochunga|dekhta|dekhte|dekh\s+ke|thodi\s+der)\b", re.I)
_ACCEPT = re.compile(
    r"\b(confirm|done|final|pakka|manzoor|manjoor|accept|accepted|approved|book)\b|\border\b.{0,12}\b(kar|karo|kardo|krdo|laga|lagao|"
    r"lagado|place|de)\b|^\s*(bhej|bhijwa)\s*(do|dijiye|dena|o)\b|^\s*bhejo\b", re.I)
_NOT_ACCEPT = re.compile(r"\b(nahi|nahin|nai|not|mat|don'?t|kab|kya|agar|if|but|lekin|par|pehle)\b|\?", re.I)


def classify_reply(text: str, u: MessageUnderstanding) -> QuoteReply | None:
    """
    How a message without products answers an open quotation; None if it does
    not. Only an unqualified yes counts as acceptance: "confirm kab hoga?" or
    "haan par rate kam karo" does not.
    """
    if u.extraction is not None and u.extraction.items:
        return None
    norm = normalize(text)
    if _NEGOTIATE.search(norm):
        # "rate zyada hai, nahi chahiye" is a refusal, not a negotiation.
        return QuoteReply.REJECT if re.search(r"\b(nahi|nahin|nai)\s+(chahiye|chaiye|lena)\b", norm) else QuoteReply.NEGOTIATE
    if _LATER.search(norm):
        return QuoteReply.LATER
    confirmation = u.extraction.confirmation if u.extraction else None
    if _REJECT.search(norm) or confirmation == Confirmation.NO:
        return QuoteReply.REJECT
    if confirmation == Confirmation.YES:
        return QuoteReply.ACCEPT
    if _ACCEPT.search(norm) and not _NOT_ACCEPT.search(norm) and "?" not in text:
        return QuoteReply.ACCEPT
    return None
