"""
Language resources for Hindi, Hinglish and English retailer messages.

Everything here is deterministic data plus small pure helpers. It is
shared by the rule-based extractor (the fallback when no LLM is
available), the LLM output guards and the product resolver.

Unit words map to a canonical unit *name*. Two names are treated as the
same unit only when listed in UNIT_EQUIVALENTS, and that never changes a
quantity: "5 dabbe" of a product sold per "tin" is 5 tins. There is no
packaging conversion (carton -> packets) anywhere, because the catalogue
does not define one (Product has a single `unit` string).

The lists are a starting vocabulary, not a complete one. Distributors
will need per-tenant aliases (see the report: no alias model exists).
"""

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches


# --- Devanagari -------------------------------------------------------------

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

# Common words written in Devanagari, mapped to the Latin spelling the rest
# of the lexicon uses. Whole-word replacement only.
DEVANAGARI_WORDS: dict[str, str] = {
    "भेजो": "bhejo", "भेज": "bhej", "भेजना": "bhejna", "भेजें": "bhejo", "दो": "do",
    "देना": "dena", "दीजिए": "dijiye", "चाहिए": "chahiye", "और": "aur", "कर": "kar",
    "करो": "karo", "का": "ka", "के": "ke", "की": "ki", "वाला": "wala", "वाले": "wale",
    "भैया": "bhaiya", "भाई": "bhai", "जी": "ji", "कल": "kal", "आज": "aaj",
    "कार्टन": "carton", "पैकेट": "packet", "डब्बा": "dabba", "डब्बे": "dabbe",
    "डिब्बा": "dabba", "डिब्बे": "dabbe", "बोतल": "bottle", "किलो": "kilo", "लीटर": "litre",
    "पेटी": "peti", "दर्जन": "darjan",
    "तेल": "tel", "चीनी": "chini", "नमक": "namak", "आटा": "atta", "चावल": "chawal",
    "दाल": "dal", "साबुन": "sabun", "बिस्किट": "biscuit", "चाय": "chai", "पत्ती": "patti",
    "दूध": "doodh", "घी": "ghee", "हल्दी": "haldi", "मिर्च": "mirch", "मैगी": "maggi",
    "पारले": "parle", "पार्ले": "parle",
    "एक": "ek", "तीन": "teen", "चार": "char", "पांच": "paanch", "पाँच": "paanch",
    "छह": "chhe", "सात": "saat", "आठ": "aath", "नौ": "nau", "दस": "das", "बीस": "bees",
    "पिछला": "pichla", "पिछले": "pichle", "पिछली": "pichli", "दोबारा": "dobara", "फिर": "phir",
    "से": "se", "वही": "wahi", "रिपीट": "repeat", "हां": "haan", "हाँ": "haan", "नहीं": "nahi", "रेट": "rate", "पेमेंट": "payment",
    "ऑर्डर": "order", "आर्डर": "order", "बदले": "badle", "कम": "kam", "हटा": "hata",
    # Brands and catalogue words whose phonetic spelling would not match the Latin name.
    "टाटा": "tata", "सर्फ": "surf", "फॉर्च्यून": "fortune", "फार्च्यून": "fortune", "फोर्च्यून": "fortune",
    "आशीर्वाद": "aashirvaad", "आशिर्वाद": "aashirvaad", "कोलगेट": "colgate", "लक्स": "lux",
    "गुड": "good", "डे": "day", "ग्राम": "gram", "पीस": "piece", "बैग": "bag", "बोरी": "bori",
    "मसाला": "masala", "नूडल्स": "noodles", "बिस्कुट": "biscuit", "टी": "tea",
}

# Phonetic fallback for Devanagari words not in the table, so that Hindi
# intent words ("खराब", "बाकी") and product words reach the Latin matchers.
# Approximate (Hindi schwa deletion is simplified); used only for matching.
_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh",
    "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d",
    "ध": "dh", "न": "n", "प": "p", "फ": "f", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r",
    "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h", "क़": "q", "ख़": "kh", "ग़": "g",
    "ज़": "z", "फ़": "f", "ड़": "r", "ढ़": "rh",
}
_VOWELS = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ए": "e", "ऐ": "ai",
           "ओ": "o", "औ": "au", "ऑ": "o", "ऋ": "ri"}
_MATRAS = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
           "ॉ": "o", "ृ": "ri", "ं": "n", "ँ": "n", "ः": "h"}
_VIRAMA, _NUKTA = "्", "़"


def _phonetic(word: str) -> str:
    chars = list(unicodedata.normalize("NFC", word))
    out: list[str] = []
    for i, ch in enumerate(chars):
        if ch == _NUKTA:
            continue
        nxt = chars[i + 1] if i + 1 < len(chars) else ""
        nxt = chars[i + 2] if nxt == _NUKTA and i + 2 < len(chars) else nxt
        if ch in _CONSONANTS:
            out.append(_CONSONANTS[ch])
            if nxt in _MATRAS or nxt == _VIRAMA:
                continue
            after = chars[i + 2] if i + 2 < len(chars) else ""
            last = not nxt or nxt not in _CONSONANTS
            # Inherent "a": dropped at the end of a word and between a vowel
            # sign and a consonant that carries its own vowel ("पारले" -> parle).
            prev_matra = i > 0 and chars[i - 1] in _MATRAS
            if last or (prev_matra and nxt in _CONSONANTS and after in _MATRAS):
                continue
            out.append("a")
        elif ch in _VOWELS:
            out.append(_VOWELS[ch])
        elif ch in _MATRAS:
            out.append(_MATRAS[ch])
        elif ch == _VIRAMA:
            continue
        else:
            out.append(ch)
    return "".join(out)

_DEVANAGARI_RE = re.compile(r"[ऀ-ॿ]+")


def _transliterate(text: str) -> str:
    return _DEVANAGARI_RE.sub(lambda m: DEVANAGARI_WORDS.get(m.group(0)) or _phonetic(m.group(0)), text)


def normalize(text: str) -> str:
    """
    Canonical form for matching: NFKC, Devanagari digits and common words
    to Latin, lower case, punctuation (except . / ₹) to spaces, single
    spaces. Splits glued quantity+unit ("2carton" -> "2 carton") but keeps
    sizes ("100g", "1kg") together.
    """
    text = unicodedata.normalize("NFKC", text).translate(_DEVANAGARI_DIGITS)
    text = _transliterate(text).lower()
    text = text.replace("₹", " rs ")
    text = re.sub(r"[^\w\s./\u0900-\u097F]", " ", text)  # keep Devanagari vowel signs
    text = re.sub(r"(?<=\d)(?=[a-z]{3,})", " ", text)  # 2carton -> 2 carton (not 100g)
    text = re.sub(r"(?<=[a-z])(?=\d)", " ", text)       # maggi2 -> maggi 2
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)     # drop dots that are not decimals
    return re.sub(r"\s+", " ", text).strip()


def compact(text: str) -> str:
    """Normalized text without spaces, e.g. 'Parle-G' and 'parle g' -> 'parleg'."""
    return normalize(text).replace(" ", "")


# --- numbers ----------------------------------------------------------------

NUMBER_WORDS: dict[str, Decimal] = {
    # Hindi / Hinglish
    "ek": Decimal(1), "ik": Decimal(1), "teen": Decimal(3), "tin": Decimal(3),
    "char": Decimal(4), "chaar": Decimal(4), "paanch": Decimal(5), "panch": Decimal(5),
    "chhe": Decimal(6), "chhah": Decimal(6), "che": Decimal(6), "saat": Decimal(7),
    "aath": Decimal(8), "nau": Decimal(9), "das": Decimal(10), "gyarah": Decimal(11),
    "barah": Decimal(12), "baarah": Decimal(12), "terah": Decimal(13), "chaudah": Decimal(14),
    "pandrah": Decimal(15), "solah": Decimal(16), "satrah": Decimal(17), "atharah": Decimal(18),
    "unnis": Decimal(19), "bees": Decimal(20), "pachees": Decimal(25), "pachis": Decimal(25),
    "tees": Decimal(30), "chalees": Decimal(40), "chalis": Decimal(40), "pachas": Decimal(50),
    "pachaas": Decimal(50), "sau": Decimal(100),
    "aadha": Decimal("0.5"), "adha": Decimal("0.5"), "dedh": Decimal("1.5"),
    "dhai": Decimal("2.5"), "dhaai": Decimal("2.5"),
    # English
    "one": Decimal(1), "two": Decimal(2), "three": Decimal(3), "four": Decimal(4),
    "five": Decimal(5), "six": Decimal(6), "seven": Decimal(7), "eight": Decimal(8),
    "nine": Decimal(9), "ten": Decimal(10), "eleven": Decimal(11), "twelve": Decimal(12),
    "fifteen": Decimal(15), "twenty": Decimal(20), "thirty": Decimal(30), "fifty": Decimal(50),
    "hundred": Decimal(100), "half": Decimal("0.5"),
}
# "do" (two) is also the verb "give" ("bhej do"); handled in context by the extractor.
AMBIGUOUS_NUMBER_WORDS: dict[str, Decimal] = {"do": Decimal(2), "doh": Decimal(2)}

_NUMERIC_RE = re.compile(r"^\d+(?:\.\d+)?$|^\d+/\d+$")


def parse_number(token: str) -> Decimal | None:
    """A token that is a number on its own: digits, decimals, fractions or number words."""
    if _NUMERIC_RE.match(token):
        try:
            if "/" in token:
                num, den = token.split("/")
                return Decimal(num) / Decimal(den) if Decimal(den) else None
            return Decimal(token)
        except (InvalidOperation, ZeroDivisionError):
            return None
    return NUMBER_WORDS.get(token)


# --- units ------------------------------------------------------------------

UNIT_WORDS: dict[str, str] = {}
# Display form used for unit_mention: the singular word the retailer used.
UNIT_MENTION_FORM: dict[str, str] = {}


def _units(canonical: str, mention: str, *words: str) -> None:
    for word in (mention, *words):
        UNIT_WORDS[word] = canonical
        UNIT_MENTION_FORM[word] = mention


_units("PIECE", "piece", "pieces", "pc", "pcs", "pis", "nos", "nag", "unit", "units")
_units("PACKET", "packet", "packets", "pkt", "pkts", "packat", "paket", "pack", "packs", "pckt", "pakit", "packt", "pakt", "pkets")
_units("POUCH", "pouch", "pouches")
_units("SACHET", "sachet", "sachets", "pudiya", "pudia")
_units("CARTON", "carton", "cartons", "ctn", "ctns", "cartoon", "cartoons", "karton", "case", "cases")
_units("CRATE", "peti", "petiyan", "petiya", "crate", "crates")
_units("BOX", "box", "boxes", "dibbi")
_units("DABBA", "dabba", "dabbe", "dabbo", "dabbon", "dabbaa", "dibba", "dibbe")
_units("TIN", "tin", "tins", "can", "cans")
_units("BOTTLE", "bottle", "bottles", "botal", "btl", "bottal", "botel")
_units("JAR", "jar", "jars", "barni")
_units("BAG", "bag", "bags", "thaila", "thaili")
_units("SACK", "bori", "katta", "sack", "sacks")
_units("DOZEN", "dozen", "dozens", "darjan", "doz", "dz")
_units("STRIP", "strip", "strips", "ladi", "patta")
_units("BUNDLE", "bundle", "bundles", "gaddi")
_units("KG", "kg", "kgs", "kilo", "kilos", "kilogram", "kilograms")
_units("GRAM", "gram", "grams", "gm", "gms", "g", "gr")
_units("LITRE", "litre", "litres", "liter", "liters", "ltr", "ltrs", "lit", "l")
_units("ML", "ml", "mls")
# "tin" is also the number three in Hinglish; as a unit it needs a quantity
# before it, which the extractor checks.

MEASURE_UNITS = frozenset({"KG", "GRAM", "LITRE", "ML"})
# Units counted in whole numbers. Measured units (kg, litre) allow decimals.
COUNTABLE_UNITS = frozenset(set(UNIT_WORDS.values()) - MEASURE_UNITS)
# Single letters that are units only straight after a number ("2 l"), never
# on their own ("Parle G").
SHORT_UNIT_WORDS = frozenset({"g", "l", "gr"})

# Different words for the same packaging, so the same count. Listed
# explicitly; anything not here is a different unit and needs clarification.
UNIT_EQUIVALENTS: tuple[frozenset[str], ...] = (
    frozenset({"DABBA", "TIN"}),
)

_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)(g|gm|gms|gram|grams|kg|kgs|ml|l|ltr|litre|liter)$")
_SIZE_UNIT = {"g": "g", "gm": "g", "gms": "g", "gram": "g", "grams": "g", "kg": "kg",
              "kgs": "kg", "ml": "ml", "l": "l", "ltr": "l", "litre": "l", "liter": "l"}


def canonical_unit(word: str | None) -> str | None:
    if not word:
        return None
    key = normalize(word)
    return UNIT_WORDS.get(key) or UNIT_WORDS.get(key.rstrip("s")) or fuzzy_unit(key)


_FUZZY_UNIT_WORDS = sorted(w for w in UNIT_WORDS if len(w) >= 5)


def fuzzy_unit(word: str) -> str | None:
    """A misspelled packaging word ("cartun", "pakcet"); only used right after a number."""
    if len(word) < 5:
        return None
    match = get_close_matches(word, _FUZZY_UNIT_WORDS, n=1, cutoff=0.8)
    return UNIT_WORDS[match[0]] if match else None


def unit_mention_form(word: str) -> str:
    return UNIT_MENTION_FORM.get(word, word)


def units_compatible(a: str | None, b: str | None) -> bool:
    """Same canonical unit, or listed as equivalent names for one packaging."""
    if a is None or b is None:
        return False
    return a == b or any(a in group and b in group for group in UNIT_EQUIVALENTS)


def parse_size(token: str) -> str | None:
    """'100g' -> '100g', '1ltr' -> '1l', '500gm' -> '500g'. None if not a size."""
    match = _SIZE_RE.match(token)
    if not match:
        return None
    amount = Decimal(match.group(1)).normalize()
    return f"{amount:f}{_SIZE_UNIT[match.group(2)]}"


def sizes_in(text: str) -> set[str]:
    """All pack sizes mentioned in a text, including spaced forms ('1 kg')."""
    norm = normalize(text)
    found = {s for tok in norm.split() if (s := parse_size(tok))}
    for amount, unit in re.findall(r"(\d+(?:\.\d+)?)\s(g|gm|gms|kg|kgs|ml|ltr|litre|liter|l)\b", norm):
        found.add(parse_size(f"{amount}{unit}"))
    return {s for s in found if s}


# --- product vocabulary -----------------------------------------------------

# Hindi / Hinglish product words -> English catalogue words. Used to expand
# a mention before matching; the original mention is always kept.
PRODUCT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "tel": ("oil",), "tail": ("oil",),
    "sarso": ("mustard",), "sarson": ("mustard",), "sarsoo": ("mustard",),
    "nariyal": ("coconut",), "mungfali": ("groundnut",), "moongfali": ("groundnut",),
    "chini": ("sugar",), "cheeni": ("sugar",), "shakkar": ("sugar",),
    "namak": ("salt",), "chawal": ("rice",), "chaawal": ("rice",),
    "aata": ("atta", "flour"), "atta": ("atta", "flour"), "ata": ("atta", "flour"), "maida": ("maida", "flour"),
    "besan": ("besan", "gram flour"), "daal": ("dal",), "dal": ("dal",),
    "sabun": ("soap",), "saboon": ("soap",), "chai": ("tea",), "patti": ("tea",),
    "doodh": ("milk",), "dudh": ("milk",), "biskut": ("biscuit",), "biskit": ("biscuit",),
    "biscut": ("biscuit",), "biscuits": ("biscuit",), "haldi": ("turmeric",),
    "mirch": ("chilli",), "mirchi": ("chilli",), "dhaniya": ("coriander",),
    "jeera": ("cumin",), "suji": ("suji", "semolina"), "sooji": ("suji", "semolina"),
    "rava": ("suji", "semolina"), "makhan": ("butter",), "anda": ("egg",), "ande": ("egg",),
    "machis": ("matchbox",), "maachis": ("matchbox",), "manjan": ("toothpaste",),
    "sarf": ("detergent",), "surf": ("detergent", "surf"), "noodles": ("noodles",),
    "thanda": ("soft drink",), "cold": ("soft drink",),
}

# Brand spellings and abbreviations retailers commonly use.
BRAND_ALIASES: dict[str, str] = {
    "pg": "parle g", "parleg": "parle g", "parlay": "parle", "parlegi": "parle g",
    "maggie": "maggi", "magi": "maggi", "megi": "maggi", "britania": "britannia",
    "brittania": "britannia", "amul": "amul", "aashirwad": "aashirvaad",
    "ashirwad": "aashirvaad", "ashirvad": "aashirvaad", "fortun": "fortune",
    "forchun": "fortune", "farchun": "fortune", "forchune": "fortune", "magii": "maggi", "maggii": "maggi",
    "colget": "colgate", "kolgate": "colgate", "surf excel": "surf excel",
}


# --- function words ---------------------------------------------------------

# Words that are never part of a product mention.
FILLER_WORDS = frozenset({
    "bhaiya", "bhaiyya", "bhaiyaa", "bhai", "bhaisahab", "bhaisaab", "ji", "sir", "sahab",
    "saab", "seth", "please", "pls", "plz", "plzz", "kripya", "kindly", "jaldi", "abhi",
    "bhej", "bhejo", "bhejna", "bhejdo", "bhejiye", "bhijwa", "bhijwana", "bhijwa do",
    "bheja", "bheji", "bheje", "bhijwaya", "manga", "mangaya", "mangwaya", "liya", "liye", "tha", "thi", "the",
    "dena", "de", "dijiye", "dijie", "dedo", "chahiye", "chaiye", "chahie", "chahiya",
    "mangta", "mangwana", "mangwa", "kar", "karo", "kardo", "karna", "karde", "dalo",
    "daal do", "add", "order", "mujhe", "mujhko", "hume", "humein", "humko", "hamko",
    "hame", "mere", "mera", "meri", "liye", "ka", "ke", "ki", "ko", "wala", "wale",
    "wali", "se", "me", "mein", "bhi", "aur", "and", "the", "a", "an", "of", "send",
    "need", "want", "give", "also", "aaj", "kal", "parso", "tak", "hai", "h", "hain",
    "thoda", "bas", "ok", "okay", "dukaan", "dukan", "saath", "sath", "likh", "likho",
    "lo", "lena", "rakh", "rakho", "rakhna", "is", "baar", "bar", "time", "to", "toh",
    "for", "me", "my", "i", "we", "us", "pe", "par", "per", "naya", "nayi", "bhejte",
    "dijiyega", "dena", "hoga", "chahta", "chahte", "x", "with", "plus",
    # English
    "can", "could", "would", "will", "you", "your", "kindly", "tomorrow", "today", "asap", "urgent",
    "urgently", "by", "on", "at", "in", "some", "them", "it", "this", "that", "sir", "madam", "hi", "hello",
    "as", "nos",
})

# Words that separate items in a list.
SEPARATOR_WORDS = frozenset({"aur", "and", "or", "tatha", "evam", "also", "plus"})

AFFIRMATIVE = frozenset({
    "haan", "han", "ha", "haa", "hanji", "haanji", "ji haan", "yes", "y", "yess", "ok",
    "okay", "okk", "theek", "thik", "theek hai", "thik hai", "sahi", "done", "confirm",
    "confirmed", "chalega", "chalo", "bilkul", "bhej do", "kar do", "haan bhej do", "👍",
})
NEGATIVE = frozenset({
    "nahi", "nahin", "nai", "na", "no", "nope", "mat", "rehne do", "rahne do", "cancel",
    "mat bhejo", "mat bhejna", "nahi chahiye",
})
