"""
Product resolution: retailer wording -> one product of *this* distributor.

Deterministic, no LLM: an id can only come from the catalogue loaded here,
which is filtered by distributor_id and is_active. The LLM never sees or
produces product ids.

Scoring (0..1) combines:
  - SKU or exact-name equality;
  - token coverage of the mention against the product's name, brand and
    category, after Hindi/Hinglish synonyms and brand aliases
    ("tel" -> oil, "pg" -> parle g) and fuzzy matching of misspellings;
  - how much of the product's own name the mention covers (so "Maggi
    Masala" prefers "Maggi Masala Noodles" over "Maggi Atta Noodles");
  - pack size ("100g") and packaging unit agreement.

A product is selected only when it is clearly ahead of every other
candidate. Otherwise the result asks for clarification and lists the
alternatives: a similar name is never enough on its own.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, Field

from sqlmodel import Session, select

from src.models.category import Category
from src.models.product import Product
from src.services.ai.lexicon import (
    BRAND_ALIASES,
    FILLER_WORDS,
    PRODUCT_SYNONYMS,
    canonical_unit,
    compact,
    normalize,
    parse_size,
    sizes_in,
    units_compatible,
)
from src.services.ai.policy import product_thresholds


# Thresholds (settings AI_PRODUCT_*; see policy.product_thresholds):
#   match      minimum score to select a product        (default 0.75)
#   candidate  minimum score to offer it as an option   (default 0.55)
#   clear lead the winner must beat the runner-up by this much (default 0.08)
MAX_ALTERNATIVES = 5
MAX_CATALOG = 20000

# Words too generic to identify a product on their own.
_GENERIC = frozenset({"pack", "packet", "pkt", "box", "piece", "pcs", "item", "maal", "saman", "samaan", "wala"})


class MatchingMethod(str, Enum):
    SKU_EXACT = "SKU_EXACT"
    EXACT_NAME = "EXACT_NAME"
    SYNONYM = "SYNONYM"
    FUZZY = "FUZZY"
    UNIT_TIEBREAK = "UNIT_TIEBREAK"
    NONE = "NONE"


class ClarificationReason(str, Enum):
    AMBIGUOUS = "AMBIGUOUS"
    NO_MATCH = "NO_MATCH"
    EMPTY_MENTION = "EMPTY_MENTION"


class AlternativeMatch(BaseModel):
    product_id: UUID
    product_name: str
    unit: str
    confidence: float


class ProductResolution(BaseModel):
    product_mention: str | None
    matched_product_id: UUID | None = None
    matched_product_name: str | None = None
    matched_unit: str | None = None
    confidence: float = Field(default=0.0, ge=0, le=1)
    matching_method: MatchingMethod = MatchingMethod.NONE
    alternative_matches: list[AlternativeMatch] = Field(default_factory=list)
    requires_clarification: bool = True
    clarification_reason: ClarificationReason | None = None


@dataclass(frozen=True)
class CatalogProduct:
    id: UUID
    name: str
    sku: str
    unit: str
    brand: str | None = None
    category: str | None = None
    category_id: UUID | None = None
    # derived
    tokens: frozenset[str] = field(default=frozenset(), compare=False)
    name_tokens: tuple[str, ...] = field(default=(), compare=False)
    sizes: frozenset[str] = field(default=frozenset(), compare=False)
    compact_name: str = field(default="", compare=False)
    compact_sku: str = field(default="", compare=False)
    unit_canonical: str | None = field(default=None, compare=False)

    @classmethod
    def build(cls, *, id: UUID, name: str, sku: str, unit: str, brand: str | None = None,
              category: str | None = None, category_id: UUID | None = None) -> "CatalogProduct":
        sizes = frozenset(sizes_in(name) | sizes_in(sku))
        name_tokens = tuple(t for t in _words(name) if not parse_size(t) and not t.isdigit())
        extra = [*_words(brand or ""), *_words(category or "")]
        tokens = frozenset(_singular(t) for t in (*name_tokens, *extra, *_words(sku)))
        return cls(
            id=id, name=name, sku=sku, unit=unit, brand=brand, category=category, category_id=category_id,
            tokens=tokens, name_tokens=tuple(_singular(t) for t in name_tokens), sizes=sizes,
            compact_name="".join(name_tokens), compact_sku=compact(sku),
            unit_canonical=canonical_unit(unit),
        )


def _words(text: str) -> list[str]:
    return [w for w in normalize(text).split() if w]


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _expand_mention(mention: str) -> tuple[list[set[str]], bool, str]:
    """Mention -> per-word alternative spellings, whether a synonym/alias was used, compact core."""
    norm = normalize(mention)
    used = False
    for alias, target in sorted(BRAND_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if f" {alias} " in f" {norm} ":
            norm = f" {norm} ".replace(f" {alias} ", f" {target} ").strip()
            used = used or alias != target
    groups: list[set[str]] = []
    core: list[str] = []
    for word in norm.split():
        if word in FILLER_WORDS or parse_size(word) or word.isdigit():
            continue
        core.append(_singular(word))
        options = {_singular(word), word}
        if word in PRODUCT_SYNONYMS:
            for synonym in PRODUCT_SYNONYMS[word]:
                options.update(_singular(s) for s in synonym.split())
            used = True
        groups.append(options)
    return groups, used, "".join(core)


def _word_similarity(options: set[str], product: CatalogProduct) -> float:
    best = 0.0
    for option in options:
        if option in product.tokens:
            return 1.0
        for token in product.tokens:
            if len(option) >= 4 and len(token) >= 4:
                ratio = SequenceMatcher(None, option, token).ratio()
                if ratio >= 0.75:
                    best = max(best, ratio * 0.95)
        # "parleg" vs product tokens "parle" + "g"
        if len(option) >= 4 and option in product.compact_name:
            best = max(best, 0.9)
    return best


def score_product(mention: str, product: CatalogProduct, *, size: str | None = None,
                  unit: str | None = None) -> tuple[float, MatchingMethod]:
    mention_compact = compact(mention)
    if mention_compact and mention_compact == product.compact_sku:
        return 1.0, MatchingMethod.SKU_EXACT

    groups, used_synonym, core = _expand_mention(mention)
    groups = [g for g in groups if not g <= _GENERIC] or groups
    if not groups:
        return 0.0, MatchingMethod.NONE

    mention_sizes = ({size} if size else set()) | sizes_in(mention)
    if core and core == "".join(product.name_tokens):
        base, method = 1.0, MatchingMethod.EXACT_NAME
    else:
        sims = [_word_similarity(g, product) for g in groups]
        if min(sims) == 0.0:
            # every word the retailer used must match something
            coverage = sum(sims) / len(sims) * 0.6
        else:
            coverage = sum(sims) / len(sims)
        covered = sum(
            1 for t in product.name_tokens
            if any(t in g or any(len(o) >= 4 and SequenceMatcher(None, o, t).ratio() >= 0.75 for o in g)
                   for g in groups)
        )
        product_coverage = covered / len(product.name_tokens) if product.name_tokens else 1.0
        base = 0.8 * coverage + 0.2 * product_coverage
        method = MatchingMethod.SYNONYM if used_synonym else MatchingMethod.FUZZY

    if mention_sizes:
        if product.sizes & mention_sizes:
            base = min(1.0, base + 0.1)
        elif product.sizes:
            base *= 0.5
        else:
            base *= 0.9
    unit_canonical = canonical_unit(unit)
    if unit_canonical and units_compatible(unit_canonical, product.unit_canonical):
        base = min(1.0, base + 0.03)
    return round(base, 4), method


def resolve_mention(
    mention: str | None,
    catalog: Sequence[CatalogProduct],
    *,
    size: str | None = None,
    unit: str | None = None,
    thresholds: tuple[float, float, float] | None = None,
) -> ProductResolution:
    """`thresholds` (match, candidate, lead) overrides the configured policy (evaluation sweeps)."""
    if not mention or not mention.strip():
        return ProductResolution(product_mention=mention, clarification_reason=ClarificationReason.EMPTY_MENTION)

    # An exact SKU identifies one product (SKUs are unique per distributor).
    mention_compact = compact(mention)
    sku_hits = [p for p in catalog if mention_compact and p.compact_sku == mention_compact]
    if len(sku_hits) == 1:
        product = sku_hits[0]
        return ProductResolution(
            product_mention=mention, matched_product_id=product.id, matched_product_name=product.name,
            matched_unit=product.unit, confidence=1.0, matching_method=MatchingMethod.SKU_EXACT,
            requires_clarification=False,
        )

    match_threshold, candidate_threshold, clear_lead = thresholds or product_thresholds()
    scored = sorted(
        ((p, *score_product(mention, p, size=size, unit=unit)) for p in catalog),
        key=lambda t: (-t[1], t[0].name, str(t[0].id)),
    )
    candidates = [(p, s, m) for p, s, m in scored if s >= candidate_threshold]

    def alternatives(items: Iterable[tuple[CatalogProduct, float, MatchingMethod]]) -> list[AlternativeMatch]:
        return [AlternativeMatch(product_id=p.id, product_name=p.name, unit=p.unit, confidence=round(s, 3))
                for p, s, _ in list(items)[:MAX_ALTERNATIVES]]

    if not candidates or candidates[0][1] < match_threshold:
        return ProductResolution(
            product_mention=mention,
            confidence=round(candidates[0][1], 3) if candidates else 0.0,
            alternative_matches=alternatives(candidates),
            clarification_reason=ClarificationReason.NO_MATCH,
        )

    top_product, top_score, top_method = candidates[0]
    close = [c for c in candidates if top_score - c[1] < clear_lead]
    winner = None
    if len(close) == 1:
        winner = (top_product, top_score, top_method)
    elif unit:
        unit_canonical = canonical_unit(unit)
        fitting = [c for c in close if units_compatible(unit_canonical, c[0].unit_canonical)]
        if len(fitting) == 1:
            winner = (fitting[0][0], fitting[0][1], MatchingMethod.UNIT_TIEBREAK)

    if winner is None:
        return ProductResolution(
            product_mention=mention,
            confidence=round(top_score, 3),
            alternative_matches=alternatives(candidates),
            clarification_reason=ClarificationReason.AMBIGUOUS,
        )
    product, score, method = winner
    return ProductResolution(
        product_mention=mention,
        matched_product_id=product.id,
        matched_product_name=product.name,
        matched_unit=product.unit,
        confidence=round(score, 3),
        matching_method=method,
        alternative_matches=alternatives(c for c in candidates if c[0].id != product.id),
        requires_clarification=False,
    )


def load_catalog(session: Session, distributor_id: UUID) -> list[CatalogProduct]:
    """Active products of one distributor. The only source of product ids for matching."""
    rows = session.exec(
        select(Product, Category.name)
        .join(Category, Category.id == Product.category_id)
        .where(Product.distributor_id == distributor_id, Product.is_active == True)  # noqa: E712
        .order_by(Product.name, Product.id)
        .limit(MAX_CATALOG)
    ).all()
    return [
        CatalogProduct.build(id=p.id, name=p.name, sku=p.sku, unit=p.unit, brand=p.brand,
                             category=category, category_id=p.category_id)
        for p, category in rows
    ]


class ProductResolver:
    """Resolves mentions against one distributor's catalogue, loaded once."""

    def __init__(self, session: Session, distributor_id: UUID) -> None:
        self.distributor_id = distributor_id
        self._session = session
        self._catalog: list[CatalogProduct] | None = None

    @property
    def catalog(self) -> list[CatalogProduct]:
        if self._catalog is None:
            self._catalog = load_catalog(self._session, self.distributor_id)
        return self._catalog

    def resolve(self, mention: str | None, *, size: str | None = None, unit: str | None = None) -> ProductResolution:
        return resolve_mention(mention, self.catalog, size=size, unit=unit)

    def resolve_within(self, mention: str, product_ids: Iterable[UUID]) -> ProductResolution:
        """Resolve only among given options (answers to "which one?")."""
        allowed = set(product_ids)
        return resolve_mention(mention, [p for p in self.catalog if p.id in allowed])
