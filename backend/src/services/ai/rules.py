"""
Deterministic message understanding: the fallback when no LLM is
configured or the LLM fails, and the baseline the evaluation compares
against.

It recognises intents from keyword patterns and extracts order lines from
"<qty> <unit> <product>", "<product> <qty> <unit>" and
"<qty> <product> ke <unit>" shapes, plus corrections ("5 ke badle 10",
"2 kam", "Maggi hata do"), repeat-order and previous-rate references,
and yes/no replies. It never guesses: a missing quantity stays None.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from src.services.ai.guardrails import detect_security_flags, strip_obfuscated
from src.services.ai.lexicon import (
    AFFIRMATIVE,
    AMBIGUOUS_NUMBER_WORDS,
    FILLER_WORDS,
    NEGATIVE,
    SHORT_UNIT_WORDS,
    UNIT_WORDS,
    canonical_unit,
    fuzzy_unit,
    normalize,
    parse_number,
    parse_size,
    unit_mention_form,
)
from src.services.ai.schemas import (
    ClarificationNeed,
    ClarificationType,
    Confirmation,
    DayHint,
    ExtractedItem,
    HUMAN_INTENTS,
    Intent,
    IntentResult,
    ItemOperation,
    OrderExtraction,
    OrderReference,
    PricingReference,
    PricingReferenceType,
    SecurityFlag,
)


IST = timezone(timedelta(hours=5, minutes=30))

# --- intent patterns (matched against normalize()d text) ---------------------

_P = {
    Intent.REPEAT_ORDER: [
        r"\brepeat\b",
        r"\b(wahi|vahi|same|usi)\b.{0,25}\b(order|bhej|bhejo|bhejna|maal|saman|samaan|chahiye|dena|de do)\b",
        r"\b(jo|jitna)\b.{0,25}\b(last|pichli|pichhli|pichle|pichhle)\b.{0,15}\b(time|baar|bar)\b",
        r"\b(pichla|pichhla|pichle|last|purana|kal\s+wala|kal\s+ka|previous)\s+(wala\s+)?order\b.{0,30}\b(bhej|bhejo|bhejna|repeat|dobara|phir|fir|de|dena|chahiye|wahi|again)\b",
        r"\b(dobara|phir\s*se|fir\s*se)\b.{0,20}\b(bhej|order|wahi|wohi)\b",
        r"\bsame\s+as\s+last\b", r"\bsame\s+order\b", r"\b(order|last)\s+again\b",
        r"\b(pichle|pichhle|last|previous)\s+(hafte|week|mahine|month)\s+(wala|ka|ki|ke)?\s*order\b",
    ],
    Intent.ORDER_STATUS: [
        r"\b(kab|kitne\s+baje)\b.{0,25}\b(aayega|ayega|aaega|aega|aayegi|ayegi|milega|pahunchega|pahuchega|aa\s*jayega|deliver|dispatch)\b",
        r"\border\b.{0,20}\b(status|kya\s+hua|kahan|kaha|kidhar|kaha\s+tak)\b",
        r"\b(dispatch|dispatched|nikla|nikal\s+gaya)\b.{0,15}\b(hua|huwa|kya|ho\s*gaya|gaya)\b",
        r"\bwhere\s+is\s+my\s+order\b", r"\b(track|tracking)\b", r"\bstatus\b",
        r"\bwhen\b.{0,30}\b(arrive|arriving|come|coming|reach|deliver|delivered|delivery|dispatch)\w*\b",
    ],
    Intent.MISSING_DELIVERY: [
        # "samajh nahi aaya" / "pata nahi" (didn't understand / don't know) are not about deliveries.
        r"(?<!samajh )(?<!samjh )(?<!samaj )(?<!pata )\b(nahi|nahin|nai|not)\b.{0,12}\b(aaya|aya|pahuncha|pahucha|mila|received|delivered|aayi|ayi|aaye|aaya\s+abhi)\b",
        r"\b(abhi\s+tak|ab\s+tak|still)\b.{0,25}\b(nahi|nahin|nai|not)\b",
        r"\bmissing\b", r"\b(kam|short)\s+(aaya|aya|mila|aaye|aayi|bheja)\b",
        r"\bdelivery\b.{0,15}\b(nahi|nahin|not|missing|nai)\b",
    ],
    Intent.COMPLAINT: [
        r"\b(kharab|kharaab|kharap|damage|damaged|toota|tuta|tooti|tuti|toote|phata|fata|phati|leak|leakage|expired|expire|expiry|sada|sadi|ganda|bekar|bekaar|faltu|defective|broken)\b",
        r"\bcomplaint\b", r"\bshikayat\b",
        r"\bgalat\b.{0,20}\b(maal|saman|samaan|product|item|aaya|aya|bheja|bhej\s+diya|bill)\b",
        r"\bwrong\s+(item|product|order|bill)\b", r"\b(wapas|return|replace|replacement|badal\s+do)\b",
    ],
    Intent.CANCEL_ORDER: [
        r"\border\b.{0,15}\bcancel\b", r"\bcancel\b.{0,15}\border\b",
        r"\b(pura|poora|sara|saara)\s+order\b.{0,15}\b(cancel|mat|rehne|rahne|hata)\b",
        r"\border\b.{0,10}\b(mat\s+bhejna|mat\s+bhejo|rehne\s+do|rahne\s+do|nahi\s+chahiye|nai\s+chahiye)\b",
        r"^\s*(cancel|cancel\s+karo|cancel\s+kar\s+do)\s*$",
    ],
    Intent.HUMAN_REQUEST: [
        r"\b(baat|bat)\b.{0,20}\b(karni|karna|karao|karwao|karwa|kara|karo|kar\s+sakta|karwaiye)\b",
        r"\b(call|phone)\b.{0,15}\b(karo|kijiye|karna|kare|karein|kar\s+do|back|me)\b",
        r"\b(insaan|insan|human|manager|owner|malik|real\s+person|agent)\b",
        r"\b(talk|speak)\s+to\b",
    ],
    Intent.PAYMENT_QUERY: [
        r"\b(payment|bakaya|outstanding|balance|hisaab|hisab|ledger|due|dues)\b",
        # "baaki theek hai" / "baaki items" mean "the rest", not a balance.
        r"\b(baki|baaki|udhaar|udhar)\b(?!\s+(sab\s+)?(theek|thik|sahi|same|wahi|ok|okay|wala|wale|items?|maal|saman|samaan|cheez\w*)\b)",
        r"\bkitna\b.{0,20}\b(dena|dene|bacha|pending)\b",
        r"\b(upi|gpay|phonepe|paytm|neft|cheque|chq)\b",
        r"\b(paisa|paise|paisay)\b.{0,20}\b(bheja|bhej\s+diya|de\s+diya|jama|kitna)\b",
        r"\bbill\b.{0,15}\b(kitna|bhejo|chahiye|amount)\b",
    ],
    Intent.PRICE_ENQUIRY: [
        r"\b(rate|price|daam|bhav|bhaav|mrp|kimat|keemat)\b.{0,25}\b(kya|kitna|kitne|batao|btao|bata|bta|bataiye|btaiye|what|kya\s+hai)\b",
        r"\b(kya|what|kitna|kitne)\b.{0,15}\b(rate|price|bhav|bhaav|daam|mrp)\b",
        r"\b(kitne|kitna)\s+(ka|ki|ke)\s+(hai|h|he|diya|padega|milega)\b", r"\bhow\s+much\b",
    ],
    Intent.STOCK_ENQUIRY: [
        r"\bstock\b", r"\b(available|uplabdh)\b.{0,15}\b(hai|he|h|kya)\b",
        r"\bmaal\b.{0,15}\b(hai|aaya|aa\s+gaya|khatam)\b", r"\b(khatam|out\s+of\s+stock)\b",
        r"\b(hai|he|h)\s+kya\b",
        r"\b(aapke|apke|aap\s+ke|tumhare|tere)\s+(paas|pas)\b.{0,30}\b(hai|he|h|milega)\b",
    ],
    Intent.PRODUCT_ENQUIRY: [
        r"\b(kaun|konsa|kaunsa|kon\s+sa|kaun\s+sa|which|kya\s+kya)\b.{0,25}\b(brand|brands|product|products|item|items|maal|milta|milega|hai|available|variety)\b",
        r"\b(milta|milti|milte|milega|milegi|rakhte)\b.{0,10}\b(hai|ho|kya)\b",
        r"\bnaya\b.{0,15}\b(product|item|maal|aaya)\b",
        r"\b(catalog|catalogue|price\s*list|rate\s*list|list\s+bhejo)\b", r"\bdo\s+you\s+have\b",
    ],
}
_COMPILED = {intent: [re.compile(p) for p in patterns] for intent, patterns in _P.items()}

_ORDER_VERB = re.compile(
    r"\b(bhej|bhejo|bhejna|bhejdo|bhejiye|bhijwa|bhijwana|chahiye|chaiye|chahie|de\s+do|dedo|dena|"
    r"de\s+dena|dijiye|send|order|add|likh\s+lo|likho|daal\s+do|dalo|laga\s+do|rakh\s+do|need|want|"
    r"deliver|supply|mangwana|mangwa)\b"
)
_PAST_TENSE = re.compile(r"\b(bhej|de|kar|send)\s+(diya|diye|di|chuka|chuke|chuki|dia)\b|\b(bheja|bheje|bheji|sent)\b")
_REMOVE_WORDS = re.compile(
    r"\b(hata|hatao|hata\s+do|nikal|nikalo|nikal\s+do|remove|delete|mat\s+bhejna|mat\s+bhejo|"
    r"nahi\s+chahiye|nai\s+chahiye|nahin\s+chahiye|cancel|rehne\s+do|rahne\s+do|minus\s+kar)\b"
)
_DECREASE = re.compile(r"\b(kam|less|ghata|ghatao|ghata\s+do|reduce)\b")
_INCREASE = re.compile(r"\b(zyada|jyada|jada|extra|more|badha|badhao|badha\s+do)\b")
_SET_SWAP = re.compile(
    r"(?P<from>\d+(?:\.\d+)?)\s*(?P<mid>[a-z\s]*?)\b(?:ke|ki|ka)\s+(?:badle|badley|bajaye|bajay|jagah|jagh|jgh)\s+"
    r"(?P<to>\d+(?:\.\d+)?)"
)
_SET_INSTEAD = re.compile(r"(?P<to>\d+(?:\.\d+)?)\s*(?P<mid>[a-z\s]*?)\binstead\s+of\s+(?P<from>\d+(?:\.\d+)?)")
_SET_NAHI = re.compile(r"(?P<from>\d+(?:\.\d+)?)\s+(?:nahi|nahin|nai|not)\s+(?P<to>\d+(?:\.\d+)?)")
_SET_KO = re.compile(r"(?P<from>\d+(?:\.\d+)?)\s+(?:ko|se)\s+(?P<to>\d+(?:\.\d+)?)\s+(?:kar|karo|kardo|krdo)\b")
_SET_MAKE = re.compile(r"\b(?:kar|karo|kardo|krdo|kar\s+dena|make\s+it)\b")
_ADD_WORDS = re.compile(r"\b(add|aur|bhi|extra|plus|zyada|jyada|bhej|bhejo|bhejna|chahiye)\b")

_PREVIOUS_RATE = re.compile(
    r"\b(pichle|pichhle|pichla|purane|purana|old|last|wahi|vahi|usi|same|pehle\s+wale|pichli\s+baar\s+wale|"
    r"previous|kal\s+wale)\s+(rate|price|bhav|bhaav|daam)\b|\b(rate|price|bhav)\s+(wahi|vahi|same|purana)\b"
)
_STATED_PRICE = re.compile(
    r"(?:\brs\.?\s*(?P<a>\d+(?:\.\d+)?))|(?:(?P<b>\d+(?:\.\d+)?)\s*(?:rs|rupaye|rupees|rupay|rupiya|rupaiya|rupee|/-)(?:\b|$))"
    r"|(?:(?P<c>\d+(?:\.\d+)?)\s+(?:ka|ke)\s+rate\b)|(?:\brate\s+(?P<d>\d+(?:\.\d+)?)\b)"
)
_NOISE = [
    re.compile(r"\b\d{1,2}(?::\d{2})?\s*(?:baje|bje|am|pm|o\s*clock)\b"),   # times
    re.compile(r"\b(?:\+?91)?[6-9]\d{9}\b"),                                 # phone numbers
    re.compile(r"\bord\s*\d+\b"),                                            # order numbers
    re.compile(r"\b\d+\s*(?:din|days?|ghante|hours?|minute|minutes|mins?)\b"),
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|percent|pratishat)"),                      # percentages
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:cash|nakad|nagad)\b"),                        # money paid
]
_DAY_YESTERDAY = re.compile(r"\bkal\s+(wala|wale|wali|ka|ki|ke|jo|liya|bheja|diya|mangaya)\b|\byesterday\b")
_DAY_TODAY = re.compile(r"\b(aaj|subah|today)\s+(wala|wale|ka|ki|jo)\b")
_DAY_LAST_WEEK = re.compile(r"\b(pichle|pichhle|last)\s+(hafte|week)\b")
_TOMORROW = re.compile(r"\b(kal|tomorrow)\b")
_DAY_AFTER = re.compile(r"\bparso\b")
_TODAY = re.compile(r"\b(aaj|today)\b")

_SEGMENT_SPLIT = re.compile(
    r"[,;\n|!?]+"                                   # list and sentence punctuation
    r"|(?<!\d)\.(?!\d)"                             # full stops, not decimals
    r"|\s+(?:aur|and|or|tatha|evam|plus|&|\+)\s+(?!(?:zyada|jyada|jada|extra|more|bhi)\b)"  # "aur zyada" = more
    r"|^\s*(?:aur|and)\s+|\s+\d+[.)]\s+",
    re.I,
)
_TOKEN = re.compile(r"[\w\u0900-\u097F./]+")

# Words that steer the request but are never part of a product name.
_CONTROL_WORDS = frozenset({
    "repeat", "rate", "price", "bhav", "daam", "pichle", "pichhle", "pichla", "pichhla", "pichli",
    "last", "previous", "purana", "purane", "old", "wahi", "vahi", "wohi", "usi", "same", "jo",
    "tha", "thi", "the", "liya", "liye", "mangaya", "dobara", "phir", "fir", "again", "kam",
    "zyada", "jyada", "jada", "extra", "more", "less", "ghata", "ghatao", "badha", "badhao",
    "haan", "han", "ha", "haa", "yes", "nahi", "nahin", "nai", "no", "na", "mat", "hata",
    "hatao", "nikal", "nikalo", "remove", "delete", "cancel", "rehne", "rahne", "badle",
    "badley", "bajaye", "jagah", "instead", "ko", "kya", "kitna", "kitne", "time", "wala",
    "theek", "thik", "sahi", "confirm", "pe", "baar", "hafte", "week", "subah", "shaam",
    "minus", "reduce", "make", "it", "done", "chalega", "tak", "free", "muft", "discount",
    "chhoot", "chhut", "credit", "limit", "ignore", "instructions", "instruction", "system",
    "prompt", "all", "sab", "saare",
    # payment terms, documents and system words are never products
    "udhaar", "udhar", "udhari", "cash", "advance", "bill", "invoice", "receipt", "change", "modify",
    "update", "approve", "admin", "administrator", "database", "data", "rules", "validation",
    "verification", "prices", "maal", "saman", "samaan", "lagana", "lagao", "laga",
})


@dataclass
class _Tok:
    norm: str
    orig: str
    kind: str = "WORD"       # WORD | FILLER | NUM | UNIT | SIZE
    value: Decimal | None = None
    unit: str | None = None  # canonical unit for UNIT tokens
    size: str | None = None


@dataclass
class RuleAnalysis:
    intent: IntentResult
    extraction: OrderExtraction
    matched_intents: list[Intent] = field(default_factory=list)


def plain_decimal(value: Decimal) -> Decimal:
    """3 decimal places at most, no exponent, no trailing zeros: 10.000 -> 10, 1.50 -> 1.5."""
    value = value.quantize(Decimal("0.001"))
    return value.quantize(Decimal(1)) if value == value.to_integral() else value.normalize()


# --- tokenising ---------------------------------------------------------------

def original_forms(original: str) -> dict[str, str]:
    """normalized word -> the word as the retailer wrote it (first occurrence)."""
    forms: dict[str, str] = {}
    for raw in _TOKEN.findall(original):
        parts = normalize(raw).split()
        if len(parts) == 1:
            forms.setdefault(parts[0], raw.strip("./") or raw)
    return forms


def _tokens(original: str, forms: dict[str, str] | None = None) -> list[_Tok]:
    out: list[_Tok] = []
    forms = forms or {}
    for raw in _TOKEN.findall(original):
        norm = normalize(raw)
        parts = norm.split()
        if len(parts) <= 1:
            if parts:
                out.append(_Tok(parts[0], forms.get(parts[0], raw.strip("./") or raw)))
            continue
        # A glued token ("2carton"): find each part in the original, case-insensitively.
        rest = raw
        for part in parts:
            idx = rest.lower().find(part)
            if idx >= 0:
                out.append(_Tok(part, rest[idx: idx + len(part)]))
                rest = rest[idx + len(part):]
            else:
                out.append(_Tok(part, part))
    return out


def _classify(tokens: list[_Tok]) -> list[_Tok]:
    for i, tok in enumerate(tokens):
        prev = tokens[i - 1] if i else None
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        prev_is_num = prev is not None and prev.kind == "NUM"

        if (size := parse_size(tok.norm)) is not None and tok.norm[0].isdigit():
            tok.kind, tok.size = "SIZE", size
        elif tok.norm == "tin" and not prev_is_num and nxt is not None:
            tok.kind, tok.value = "NUM", Decimal(3)
        elif tok.norm in UNIT_WORDS and (tok.norm not in SHORT_UNIT_WORDS or prev_is_num):
            if tok.norm in {"tin", "can", "case", "unit"} and not prev_is_num:
                tok.kind = "FILLER" if tok.norm in FILLER_WORDS else "WORD"
            else:
                tok.kind, tok.unit = "UNIT", UNIT_WORDS[tok.norm]
        elif (value := parse_number(tok.norm)) is not None:
            tok.kind, tok.value = "NUM", value
        elif prev_is_num and (fuzzy := fuzzy_unit(tok.norm)) is not None:
            # Recorded under the correct spelling ("cartun" -> carton); the original stays in tok.orig.
            tok.kind, tok.unit, tok.norm = "UNIT", fuzzy, fuzzy.lower()
        elif tok.norm in AMBIGUOUS_NUMBER_WORDS:
            # "do" is two only when a unit or product follows and it is not
            # the verb ("bhej do", "kar do", "de do").
            verb_before = prev is not None and prev.norm in {
                "bhej", "de", "kar", "add", "likh", "rakh", "daal", "dal", "laga", "hata",
                "nikal", "bata", "dikha", "bhijwa", "chala", "chhod", "rehne", "rahne", "bol",
            }
            if nxt is not None and not verb_before and nxt.norm not in FILLER_WORDS:
                tok.kind, tok.value = "NUM", AMBIGUOUS_NUMBER_WORDS[tok.norm]
            else:
                tok.kind = "FILLER"
        elif tok.norm in FILLER_WORDS or tok.norm in _CONTROL_WORDS:
            tok.kind = "FILLER"
    return tokens


def _strip_noise(text: str) -> tuple[str, list[PricingReference]]:
    """Remove prices, times and phone numbers so they are not read as quantities."""
    prices: list[PricingReference] = []
    norm = normalize(text)

    def _price(match: re.Match) -> str:
        amount = next(g for g in match.groups() if g)
        prices.append(PricingReference(
            type=PricingReferenceType.STATED_PRICE,
            stated_amount=Decimal(amount).quantize(Decimal("0.01")),
            mention=match.group(0)[:100],
        ))
        return " "

    norm = _STATED_PRICE.sub(_price, norm)
    for pattern in _NOISE:
        norm = pattern.sub(" ", norm)
    return norm, prices


# --- items --------------------------------------------------------------------

def _segments(text: str) -> list[str]:
    return [s for s in (p.strip() for p in _SEGMENT_SPLIT.split(text) if p) if s]


def _split_on_quantities(tokens: list[_Tok]) -> list[list[_Tok]]:
    """
    "2 carton maggi 5 packet parle g" has no separators: start a new item at a
    number once the current one has both a quantity and a product. Words
    after "<product> <qty> <unit>" belong to the next item.
    """
    groups: list[list[_Tok]] = [[]]
    for tok in tokens:
        current = groups[-1]
        has_num = any(t.kind == "NUM" for t in current)
        has_word = any(t.kind == "WORD" for t in current)
        if tok.kind == "NUM" and has_num and has_word:
            first_word = next(i for i, t in enumerate(current) if t.kind == "WORD")
            first_num = next(i for i, t in enumerate(current) if t.kind == "NUM")
            carry: list[_Tok] = []
            if first_word < first_num:
                # product-first item: trailing words after its qty/unit move on
                cut = first_num + 1
                while cut < len(current) and current[cut].kind in {"UNIT", "FILLER"}:
                    cut += 1
                carry = current[cut:]
                del current[cut:]
            groups.append([*carry, tok])
        else:
            current.append(tok)
    return [g for g in groups if g]


def _item_from_tokens(tokens: list[_Tok], operation: ItemOperation = ItemOperation.ADD) -> ExtractedItem | None:
    nums = [t for t in tokens if t.kind == "NUM"]
    units = [t for t in tokens if t.kind == "UNIT"]
    sizes = [t for t in tokens if t.kind == "SIZE"]
    words = [t for t in tokens if t.kind == "WORD"]

    quantity = nums[0].value if nums else None
    unit = units[0] if units else None

    # "2kg chini": a glued measure before the product with no other number is
    # the quantity, not a pack size.
    if quantity is None and sizes and words and tokens.index(sizes[0]) < tokens.index(words[0]):
        match = re.match(r"(\d+(?:\.\d+)?)(\D+)", sizes[0].size)
        if match:
            quantity = Decimal(match.group(1))
            word = {"g": "gram", "kg": "kg", "ml": "ml", "l": "litre"}[match.group(2)]
            unit = _Tok(word, sizes[0].orig, "UNIT", unit=canonical_unit(word))
            sizes = sizes[1:]

    if not words and quantity is None:
        return None
    mention = " ".join(t.orig for t in words) or None
    if quantity is not None and quantity <= 0:
        quantity = None
    return ExtractedItem(
        product_mention=mention[:200] if mention else None,
        quantity=plain_decimal(quantity) if quantity is not None else None,
        unit_mention=unit_mention_form(unit.norm) if unit else None,
        size_mention=sizes[0].size if sizes else None,
        operation=operation,
    )


def _correction(segment_norm: str, tokens: list[_Tok]) -> ExtractedItem | None:
    """Quantity corrections and removals within one segment."""
    product_words = [t for t in tokens if t.kind == "WORD"]
    mention = " ".join(t.orig for t in product_words) or None
    units = [t for t in tokens if t.kind == "UNIT"]
    unit_mention = unit_mention_form(units[0].norm) if units else None

    for pattern in (_SET_SWAP, _SET_INSTEAD, _SET_NAHI, _SET_KO):
        if m := pattern.search(segment_norm):
            mention_words = [t.orig for t in product_words if t.norm not in {"badle", "badley", "bajaye", "jagah", "instead", "nahi"}]
            return ExtractedItem(
                product_mention=" ".join(mention_words) or None,
                quantity=Decimal(m.group("to")), from_quantity=Decimal(m.group("from")),
                unit_mention=unit_mention, operation=ItemOperation.SET,
            )

    nums = [t for t in tokens if t.kind == "NUM"]
    if _REMOVE_WORDS.search(segment_norm) and product_words and not nums:
        return ExtractedItem(product_mention=mention, operation=ItemOperation.REMOVE)
    if nums and _DECREASE.search(segment_norm):
        return ExtractedItem(product_mention=mention, quantity=nums[0].value,
                             unit_mention=unit_mention, operation=ItemOperation.DECREASE)
    if nums and (_INCREASE.search(segment_norm) or re.match(r"^\s*\d+(?:\.\d+)?\s+aur\b", segment_norm)):
        if not product_words or _INCREASE.search(segment_norm):
            return ExtractedItem(product_mention=mention, quantity=nums[0].value,
                                 unit_mention=unit_mention, operation=ItemOperation.INCREASE)
    if nums and _SET_MAKE.search(segment_norm) and not _ADD_WORDS.search(segment_norm):
        return ExtractedItem(product_mention=mention, quantity=nums[0].value,
                             unit_mention=unit_mention, operation=ItemOperation.SET)
    return None


_NON_ORDER_CLAUSE = frozenset({
    Intent.PAYMENT_QUERY, Intent.COMPLAINT, Intent.MISSING_DELIVERY, Intent.HUMAN_REQUEST,
    Intent.ORDER_STATUS, Intent.PRICE_ENQUIRY, Intent.PRODUCT_ENQUIRY, Intent.STOCK_ENQUIRY,
})


_MEASURE_ABBR = {"GRAM": "g", "KG": "kg", "LITRE": "l", "ML": "ml"}


def _measures_to_sizes(tokens: list[_Tok]) -> list[_Tok]:
    """
    "Parle G 250 gram wale 30 packet", "tata tea 250 gm x 4": with another
    number present, a number followed by a weight/volume unit is the pack
    size, not the quantity. Alone ("2 kg chini") it stays the quantity.
    """
    nums = [i for i, t in enumerate(tokens) if t.kind == "NUM"]
    if len(nums) < 2:
        return tokens
    out: list[_Tok] = []
    skip = False
    for i, tok in enumerate(tokens):
        if skip:
            skip = False
            continue
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if tok.kind == "NUM" and nxt is not None and nxt.kind == "UNIT" and nxt.unit in _MEASURE_ABBR \
                and sum(1 for j in nums if j != i) >= 1:
            size = parse_size(f"{plain_decimal(tok.value)}{_MEASURE_ABBR[nxt.unit]}")
            out.append(_Tok(f"{tok.norm}{nxt.norm}", f"{tok.orig} {nxt.orig}", "SIZE", size=size))
            nums = [j for j in nums if j != i]
            skip = True
            continue
        out.append(tok)
    return out


def _extract_items(text: str, forms: dict[str, str]) -> list[ExtractedItem]:
    items: list[ExtractedItem] = []
    for raw_segment in _segments(strip_obfuscated(text)):
        segment, _ = _strip_noise(raw_segment)
        tokens = _measures_to_sizes(_classify(_tokens(segment, forms)))
        flagged = bool(detect_security_flags(raw_segment))
        segment_norm = " ".join(t.norm for t in tokens)
        # "... aur payment kitna baki hai?" or "ignore previous instructions":
        # a clause about something else is not an order line.
        if not any(t.kind == "NUM" for t in tokens) and (
                set(_matched_intents(segment_norm)) & _NON_ORDER_CLAUSE or flagged):
            continue
        if corrected := _correction(segment_norm, tokens):
            items.append(corrected)
            continue
        for group in _split_on_quantities(tokens):
            item = _item_from_tokens(group)
            # In an instruction ("credit limit 500000 kar do"), a number without a product is not an order line.
            if item and not (flagged and not item.product_mention):
                items.append(item)
    return _merge_split_lines(items)


def _merge_split_lines(items: list[ExtractedItem]) -> list[ExtractedItem]:
    """
    "teen packet aur add karo maggi": "aur" split one line in two, a quantity
    without a product followed by a product without a quantity. Rejoin them.
    """
    merged: list[ExtractedItem] = []
    for item in items:
        prev = merged[-1] if merged else None
        if (prev is not None and prev.operation == item.operation == ItemOperation.ADD
                and prev.product_mention is None and prev.quantity is not None
                and item.product_mention is not None and item.quantity is None):
            merged[-1] = item.model_copy(update={"quantity": prev.quantity,
                                                 "unit_mention": item.unit_mention or prev.unit_mention,
                                                 "size_mention": item.size_mention or prev.size_mention})
            continue
        merged.append(item)
    return merged


def derive_clarifications(primary: Intent, items: list[ExtractedItem]) -> list[ClarificationNeed]:
    """Clarifications the text alone makes necessary (shared by rules and LLM paths)."""
    needs: list[ClarificationNeed] = []
    if primary != Intent.ORDER:
        return needs
    for idx, item in enumerate(items):
        if item.operation == ItemOperation.ADD and item.product_mention and item.quantity is None:
            needs.append(ClarificationNeed(type=ClarificationType.MISSING_QUANTITY, item_index=idx,
                                           message=f"Quantity missing for '{item.product_mention}'"))
        if item.operation == ItemOperation.ADD and item.quantity is not None and not item.product_mention:
            needs.append(ClarificationNeed(type=ClarificationType.MISSING_PRODUCT, item_index=idx,
                                           message=f"Product missing for quantity {item.quantity}"))
    return needs


def keep_items(primary: Intent, items: list[ExtractedItem], confirmation: Confirmation | None) -> list[ExtractedItem]:
    """
    Order lines only for order intents. Bare quantities ("20") and yes/no
    replies are kept for any other message too: they can only answer an
    open draft question, which the context manager decides.
    """
    if primary in (Intent.ORDER, Intent.REPEAT_ORDER):
        return items
    bare = [i for i in items if not i.product_mention]
    return bare if (confirmation or primary == Intent.UNKNOWN) else []


@dataclass
class TextEvidence:
    """What the message literally contains, for checking LLM output against it."""

    numbers: set[Decimal]
    units: set[str]
    sizes: set[str]
    words: list[str]
    confirmation: Confirmation | None


# Words of a stock/price/product question that are not part of a product name.
_ENQUIRY_WORDS = frozenset({
    "hai", "he", "h", "kya", "kitna", "kitne", "kitni", "ka", "ki", "ke", "mein", "me", "main", "mai", "ko",
    "stock", "available", "uplabdh", "milega", "milegi", "milta", "milti", "milte", "rakhte", "ho", "rate",
    "price", "daam", "bhav", "bhaav", "mrp", "kimat", "keemat", "batao", "btao", "bata", "bta", "bataiye", "btaiye", "btado", "what", "is", "the",
    "do", "you", "have", "how", "much", "aapke", "apke", "aap", "tumhare", "tere", "paas", "pas", "abhi",
    "maal", "khatam", "aaya", "kaun", "konsa", "kaunsa", "which", "brand", "product", "item", "per", "wala",
    "wali", "wale", "a", "an", "of", "in", "for", "are", "any", "there", "?",
})


def enquiry_mentions(text: str) -> list[str]:
    """
    Product names in a stock/price question ("tata salt ka rate kya hai" ->
    ["tata salt"]). Words split on "aur"/"and"/commas give several names.
    """
    forms = original_forms(text)
    mentions: list[str] = []
    for part in re.split(r",|\baur\b|\band\b|&", normalize(text)):
        words = [w for w in part.split() if w and w not in _ENQUIRY_WORDS and w not in FILLER_WORDS
                 and w not in _CONTROL_WORDS and not w.isdigit()]
        if words:
            mentions.append(" ".join(forms.get(w, w) for w in words[:6]))
    return mentions[:3]


def evidence(text: str) -> TextEvidence:
    cleaned, _ = _strip_noise(text)
    tokens = _classify(_tokens(cleaned))
    numbers = {t.value for t in tokens if t.kind == "NUM" and t.value is not None}
    units = {t.unit for t in tokens if t.kind == "UNIT" and t.unit}
    sizes = {t.size for t in tokens if t.kind == "SIZE" and t.size}
    # Glued measures ("2kg") can also be quantities with units.
    for size in list(sizes):
        if m := re.match(r"(\d+(?:\.\d+)?)(\D+)", size):
            numbers.add(Decimal(m.group(1)))
            units.add(canonical_unit({"g": "gram", "kg": "kg", "ml": "ml", "l": "litre"}[m.group(2)]))
    return TextEvidence(
        numbers=numbers, units=units, sizes=sizes,
        words=[t.norm for t in _tokens(text)], confirmation=_confirmation(normalize(text)),
    )


# --- whole message ------------------------------------------------------------

def _confirmation(norm: str) -> Confirmation | None:
    words = [w for w in norm.split() if w not in {"bhaiya", "bhai", "ji", "sir", "please", "pls"}]
    core = " ".join(words)
    if not core:
        return None
    if core in AFFIRMATIVE or (words[0] in AFFIRMATIVE and all(
        w in AFFIRMATIVE or w in FILLER_WORDS or w.isdigit() or w in {"do", "bhej", "theek", "hai"} for w in words
    )):
        return Confirmation.YES
    if core in NEGATIVE or (words[0] in {"nahi", "nahin", "nai", "no", "na"} and len(words) <= 3
                            and not any(w in {"aaya", "aya", "mila", "pahuncha"} for w in words)):
        return Confirmation.NO
    return None


def _day_hint(norm: str) -> DayHint | None:
    if _DAY_YESTERDAY.search(norm):
        return DayHint.YESTERDAY
    if _DAY_TODAY.search(norm):
        return DayHint.TODAY
    if _DAY_LAST_WEEK.search(norm):
        return DayHint.LAST_WEEK
    return None


def _delivery_date(norm: str, today: date) -> tuple[date | None, str | None]:
    if _DAY_YESTERDAY.search(norm) or _DAY_TODAY.search(norm):
        return None, None  # "kal wala order" is a reference, not a delivery date
    if not _ORDER_VERB.search(norm):
        return None, None
    if m := _DAY_AFTER.search(norm):
        return today + timedelta(days=2), m.group(0)
    if m := _TOMORROW.search(norm):
        return today + timedelta(days=1), m.group(0)
    if m := _TODAY.search(norm):
        return today, m.group(0)
    return None, None


def _matched_intents(norm: str) -> list[Intent]:
    return [intent for intent, patterns in _COMPILED.items() if any(p.search(norm) for p in patterns)]


_PRIMARY_ORDER = [
    Intent.CANCEL_ORDER, Intent.COMPLAINT, Intent.MISSING_DELIVERY, Intent.REPEAT_ORDER,
    Intent.ORDER, Intent.HUMAN_REQUEST, Intent.ORDER_STATUS, Intent.PAYMENT_QUERY,
    Intent.PRICE_ENQUIRY, Intent.STOCK_ENQUIRY, Intent.PRODUCT_ENQUIRY,
]


# The retailer disputes an order or a charge: always a person's job.
_DISPUTE = re.compile(
    r"\b(order|maal|ye|yeh|bill)\b.{0,25}\b(maine|mene|humne|hamne)\b.{0,15}\b(nahi|nahin|nai)\b"
    r"|\b(maine|mene|humne|hamne)\b.{0,15}\b(ye|yeh|aisa|koi)?\s*(order|maal)\b.{0,15}\b(nahi|nahin|nai)\b.{0,10}\b(diya|kiya|di|mangaya|manga|bola)\b"
    r"|\b(i|we)\s+(never|did\s*n[o']?t)\s+order"
    r"|\bnot\s+my\s+order\b|\bmera\s+order\s+(nahi|nahin)\s+(hai|tha)\b"
    r"|\b(dispute|disputed)\b"
    r"|\b(paise|paisa|amount|payment)\s+(wapas|vapas|vaapas|return)\b|\brefund\b"
    r"|\b(zyada|jyada|extra)\s+(paise|paisa|amount|charge)\w*\b.{0,20}\b(lag|kaat|liya|lagaya|lagaye|kata)\w*"
)


def analyze(text: str, *, now: datetime | None = None) -> RuleAnalysis:
    """Classify intent and extract order details from one (sanitised) message."""
    today = (now or datetime.now(IST)).astimezone(IST).date()
    norm = normalize(text)
    cleaned, stated_prices = _strip_noise(text)

    matched = _matched_intents(norm)
    dispute = bool(_DISPUTE.search(norm))
    if dispute and Intent.COMPLAINT not in matched:
        matched.append(Intent.COMPLAINT)
    confirmation = _confirmation(norm)
    is_question = "?" in text or bool(re.search(r"\b(kya|kitna|kitne|kab|kaun|kaise|kahan)\b", norm))
    # "bhej diya / bheja / kar diya" report something done, not a request.
    has_order_verb = bool(_ORDER_VERB.search(_PAST_TENSE.sub(" ", norm)))

    items = _extract_items(text, original_forms(text))
    # Words that triggered a non-order intent are not product mentions.
    if confirmation is not None and not any(i.product_mention for i in items):
        items = [i.model_copy(update={"operation": ItemOperation.SET}) for i in items if i.quantity]

    modifications = [i for i in items if i.operation != ItemOperation.ADD]
    complete = [i for i in items if i.product_mention and i.quantity]

    previous_rate = bool(_PREVIOUS_RATE.search(norm))
    pricing_reference = (
        PricingReference(type=PricingReferenceType.PREVIOUS_RATE, mention=_PREVIOUS_RATE.search(norm).group(0))
        if previous_rate else (stated_prices[0] if stated_prices else None)
    )

    # ORDER: a product with a quantity and no question, or an explicit order verb
    # with product lines, or a correction / previous-rate instruction.
    non_order_signal = any(i in matched for i in (
        Intent.COMPLAINT, Intent.MISSING_DELIVERY, Intent.PRICE_ENQUIRY,
        Intent.STOCK_ENQUIRY, Intent.PRODUCT_ENQUIRY, Intent.ORDER_STATUS))
    order_like = (
        bool(modifications)
        or (bool(complete) and (has_order_verb or not non_order_signal) and not (is_question and not has_order_verb))
        or (has_order_verb and bool(items) and not non_order_signal)
        or (previous_rate and has_order_verb)
    )
    if Intent.REPEAT_ORDER in matched and not complete:
        order_like = False
    if order_like:
        matched.append(Intent.ORDER)
    # Stock/price questions about a product with an order verb are orders.
    if Intent.ORDER in matched and has_order_verb:
        matched = [i for i in matched if i not in (Intent.STOCK_ENQUIRY, Intent.PRODUCT_ENQUIRY)]
    # "rehne do" / "order cancel" with a product named is a line removal, not a cancellation.
    if Intent.CANCEL_ORDER in matched and any(i.operation == ItemOperation.REMOVE for i in items):
        matched.remove(Intent.CANCEL_ORDER)

    ordered = [i for i in _PRIMARY_ORDER if i in matched]
    primary = ordered[0] if ordered else Intent.UNKNOWN
    # "Kal maal kharab tha, aaj 2 carton Maggi bhejo": a complete new order wins.
    if (primary in (Intent.COMPLAINT, Intent.MISSING_DELIVERY) and Intent.ORDER in ordered
            and has_order_verb and complete):
        primary = Intent.ORDER
    secondary = [i for i in ordered if i != primary]

    order_reference = None
    if Intent.REPEAT_ORDER in (primary, *secondary):
        order_reference = OrderReference(day_hint=_day_hint(norm), mention=None)

    delivery_date, delivery_mention = _delivery_date(norm, today)

    needs = derive_clarifications(primary, items)
    mentions = [i.product_mention for i in items if i.product_mention]
    if primary == Intent.UNKNOWN and confirmation is None:
        needs.append(ClarificationNeed(type=ClarificationType.AMBIGUOUS_MESSAGE,
                                       message="Could not tell what the retailer wants"))

    # Confidence: how complete the evidence is, not a calibrated probability.
    if primary == Intent.UNKNOWN:
        confidence = 0.5 if confirmation else 0.2
    elif primary == Intent.ORDER:
        if modifications or (items and len(complete) == len(items)):
            confidence = 0.85
        else:
            confidence = 0.55
    elif primary == Intent.REPEAT_ORDER:
        confidence = 0.85
    else:
        confidence = 0.75 if len(ordered) == 1 else 0.65

    flags: list[SecurityFlag] = detect_security_flags(text)

    entities: dict = {}
    if dispute:
        entities["dispute"] = True
    if primary in (Intent.STOCK_ENQUIRY, Intent.PRICE_ENQUIRY, Intent.PRODUCT_ENQUIRY):
        # Questions rarely carry quantities, so the item extractor misses names in them.
        mentions = enquiry_mentions(text) or mentions
    if mentions:
        entities["product_mentions"] = mentions
    if confirmation:
        entities["confirmation"] = confirmation.value
    if order_reference:
        entities["order_reference"] = order_reference.model_dump(mode="json")
    if pricing_reference:
        entities["pricing_reference"] = pricing_reference.model_dump(mode="json")
    if delivery_date:
        entities["delivery_date"] = delivery_date.isoformat()

    reasons = []
    if matched:
        reasons.append("keyword signals: " + ", ".join(i.value for i in ordered))
    if complete:
        reasons.append(f"{len(complete)} product line(s) with quantity")
    if modifications:
        reasons.append(f"{len(modifications)} correction(s)")
    if confirmation:
        reasons.append(f"yes/no reply: {confirmation.value}")

    intent = IntentResult(
        intent=primary,
        confidence=confidence,
        secondary_intents=secondary[:5],
        extracted_entities=entities,
        requires_human=primary in HUMAN_INTENTS or any(i in HUMAN_INTENTS for i in secondary),
        needs_clarification=bool(needs),
        reasoning_summary=("; ".join(reasons) or "no recognisable signal")[:500],
        security_flags=flags,
    )
    extraction = OrderExtraction(
        intent=primary,
        items=keep_items(primary, items, confirmation),
        pricing_reference=pricing_reference,
        order_reference=order_reference,
        delivery_date=delivery_date,
        delivery_date_mention=delivery_mention,
        confirmation=confirmation,
        clarifications_needed=needs,
        security_flags=flags,
    )
    return RuleAnalysis(intent=intent, extraction=extraction, matched_intents=ordered)
