"""
What the retailer reads: quotation and follow-up texts, and the variables of
the matching WhatsApp templates. All values come from the stored quotation.

Kipps.AI sends approved templates only. Create two UTILITY templates (e.g. in
Hinglish) with these positional variables and put their names in
KIPPS_QUOTATION_TEMPLATE / KIPPS_FOLLOWUP_TEMPLATE (add _EN, _HI or _HINGLISH
for one language). Both take the same five:

    {{1}} retailer name      {{2}} quotation number    {{3}} items, on one line
    {{4}} total              {{5}} valid until

  quotation:  "Namaste {{1}}, aapki quotation {{2}}: {{3}}. Total {{4}}.
               {{5}} tak valid. Order karne ke liye 'haan' likhein."
  follow-up:  "Namaste {{1}}, aapki quotation {{2}} ({{3}}, total {{4}}) {{5}}
               tak valid hai. Order confirm karna hai? 'haan' likhein."
"""

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from src.models.quotation import SalesQuotation, SalesQuotationItem
from src.services.ai.decision_engine import money, qty


MAX_TEXT = 1800          # below the pipeline's reply limit and WhatsApp's 4096
MAX_ITEMS_VALUE = 500    # template bodies are limited to 1024 characters in all


def item_label(name: str, quantity: Any, unit: str) -> str:
    return f"{name} — {qty(quantity)} {unit}"


def valid_until_text(moment: datetime, tz: ZoneInfo) -> str:
    return moment.astimezone(tz).strftime("%d-%m-%Y %I:%M %p")


def _fit(rows: Sequence[str], limit: int, separator: str, more: str) -> str:
    """Whole rows only; a customer never sees a row cut in half."""
    kept: list[str] = []
    length = 0
    for index, row in enumerate(rows):
        length += len(row) + len(separator)
        if kept and length > limit - 40:
            kept.append(more.format(n=len(rows) - index))
            break
        kept.append(row)
    return separator.join(kept)


def quotation_text(quotation: SalesQuotation, items: Sequence[SalesQuotationItem], tz: ZoneInfo, *,
                   needs_approval: bool = False, intro: str | None = None, reference: str | None = None) -> str:
    rows = [
        f"{n}. {item_label(i.product_name_snapshot, i.quantity, i.unit_snapshot)} x {money(i.unit_price)}"
        f" = {money(i.line_total)}"
        for n, i in enumerate(items, 1)
    ]
    parts = [
        *([intro] if intro else []),
        f"Aapki quotation {reference or quotation.quotation_number}:",
        _fit(rows, MAX_TEXT - 400, "\n", "... aur {n} items"),
        f"Total: {money(quotation.total_amount)}",
        f"Ye rate {valid_until_text(quotation.valid_until, tz)} tak valid hai.",
    ]
    if needs_approval:
        parts.append("Ye order approval ke baad confirm hoga.")
    parts.append("Order karne ke liye 'haan' likhein. Stock order confirm hone par book hoga.")
    return "\n".join(parts)


def items_line(items: Sequence[SalesQuotationItem]) -> str:
    return _fit([f"{qty(i.quantity)} {i.unit_snapshot} {i.product_name_snapshot}" for i in items],
                MAX_ITEMS_VALUE, ", ", "aur {n} items")


def template_parameters(quotation: SalesQuotation, items: Sequence[SalesQuotationItem], retailer_name: str,
                        tz: ZoneInfo, *, reference: str | None = None) -> list[str]:
    return template_values(retailer_name[:100], reference or quotation.quotation_number, items_line(items),
                           money(quotation.total_amount), valid_until_text(quotation.valid_until, tz))


def template_values(*values: str) -> list[str]:
    """WhatsApp rejects template values with newlines, tabs or long runs of spaces."""
    return [re.sub(r"\s+", " ", value).strip() or "-" for value in values]
