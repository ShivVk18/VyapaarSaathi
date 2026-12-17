"""
OrderDecisionService: turns a deterministic ValidationReport into an
outcome, the open questions for the retailer, and a suggested reply.

No LLM is involved. The outcome follows a fixed priority:

  HUMAN_HANDOFF          a person must take over (complaint, request, conversation not AI-controlled)
  REJECTED               the retailer cannot order (inactive / unknown)
  NEEDS_CLARIFICATION    any open question other than stock
  ALTERNATIVE_AVAILABLE  stock is short and a substitute has enough
  OUT_OF_STOCK           stock is short, no substitute
  CREDIT_LIMIT_EXCEEDED  orderable, but confirmation will route to approval
  READY_FOR_CONFIRMATION everything checked; waits for the retailer's yes

PENDING_APPROVAL is set when a confirmed draft is routed to approval.

The engine never shrinks a quantity to what is in stock: it proposes the
available quantity and waits for the retailer to accept it.

Replies never mention credit balances or limits, other retailers or
internal details.
"""

from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from src.models.order_draft import DecisionOutcome
from src.services.ai.lexicon import COUNTABLE_UNITS, canonical_unit
from src.services.order_validation import STOCK_ISSUES as STOCK_CODES, Issue, IssueCode, Severity, ValidationReport

# Order in which questions are asked: identify the product, then amounts, then stock.
_QUESTION_ORDER = [
    IssueCode.NO_ITEMS, IssueCode.PRODUCT_AMBIGUOUS, IssueCode.PRODUCT_UNRESOLVED,
    IssueCode.PRODUCT_NOT_FOUND, IssueCode.PRODUCT_INACTIVE, IssueCode.DUPLICATE_PRODUCT,
    IssueCode.QUANTITY_MISSING, IssueCode.QUANTITY_INVALID, IssueCode.QUANTITY_NOT_WHOLE,
    IssueCode.QUANTITY_TOO_LARGE, IssueCode.UNIT_CONVERSION_UNDEFINED,
    IssueCode.INSUFFICIENT_STOCK, IssueCode.NO_INVENTORY,
    IssueCode.PRICE_CHANGED_SINCE_LAST_ORDER, IssueCode.DUPLICATE_ORDER,
]


def money(value: Decimal | str | None) -> str:
    if value is None:
        return "-"
    value = Decimal(value)
    return f"₹{value:,.2f}".replace(".00", "")


def qty(value: Decimal | str | None) -> str:
    if value is None:
        return "?"
    value = Decimal(value)
    return f"{value.normalize():f}" if value != value.to_integral() else f"{int(value)}"


@dataclass
class Clarification:
    id: str
    type: str
    question: str
    line_id: str | None = None
    options: list[dict[str, Any]] = field(default_factory=list)
    proposed_quantity: str | None = None
    # What a plain "yes" would do, if anything.
    accepts_yes: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "type": self.type, "question": self.question, "line_id": self.line_id,
            "options": self.options, "proposed_quantity": self.proposed_quantity,
            "accepts_yes": self.accepts_yes,
        }


@dataclass
class Decision:
    outcome: DecisionOutcome
    clarifications: list[Clarification]
    warnings: list[dict[str, Any]]
    reply: str | None
    # Set when check_decision rejected the original decision.
    check_failures: list[str] = field(default_factory=list)


class OrderDecisionService:
    def decide(
        self,
        report: ValidationReport,
        lines: list[dict[str, Any]],
        *,
        alternatives: dict[str, list[dict[str, Any]]] | None = None,
        human_reason: str | None = None,
    ) -> Decision:
        """
        `lines` are the draft lines (for mentions and candidate options);
        `alternatives` maps line_id -> in-stock substitutes.
        """
        alternatives = alternatives or {}
        by_line = {line["line_id"]: line for line in lines}
        results = {r.line_id: r for r in report.lines}
        issues = report.all_issues
        warnings = [self._warning(i) for i in issues if i.severity == Severity.WARNING]

        if human_reason:
            return Decision(DecisionOutcome.HUMAN_HANDOFF, [], warnings,
                            "Aapka message hamari team ko bhej diya gaya hai. Woh jaldi aapse sampark karenge.")

        if any(i.code in (IssueCode.RETAILER_NOT_FOUND, IssueCode.RETAILER_INACTIVE) for i in issues):
            return Decision(DecisionOutcome.REJECTED, [], warnings,
                            "Maaf kijiye, abhi aapka order process nahi ho sakta. Hamari team aapse sampark karegi.")

        open_issues = sorted(
            (i for i in issues if i.severity in (Severity.CLARIFY, Severity.BLOCKING)),
            key=lambda i: (_QUESTION_ORDER.index(i.code) if i.code in _QUESTION_ORDER else 99),
        )
        clarifications = [self._clarification(i, by_line, results, alternatives) for i in open_issues]

        if not open_issues:
            outcome = (DecisionOutcome.CREDIT_LIMIT_EXCEEDED if report.credit_limit_exceeded
                       else DecisionOutcome.READY_FOR_CONFIRMATION)
            return Decision(outcome, [], warnings, self._summary(report, credit=report.credit_limit_exceeded))

        if all(i.code in STOCK_CODES for i in open_issues):
            outcome = (DecisionOutcome.ALTERNATIVE_AVAILABLE
                       if any(alternatives.get(i.line_id or "") for i in open_issues)
                       else DecisionOutcome.OUT_OF_STOCK)
        else:
            outcome = DecisionOutcome.NEEDS_CLARIFICATION
        reply = "\n\n".join(c.question for c in clarifications[:3])
        if len(clarifications) > 3:
            reply += "\n\n(Baaki items ke baare mein inke baad poochenge.)"
        return Decision(outcome, clarifications, warnings, reply)

    # --- helpers ---------------------------------------------------------------

    @staticmethod
    def _warning(issue: Issue) -> dict[str, Any]:
        return {"code": issue.code.value, "message": issue.message, "line_id": issue.line_id,
                "details": issue.details}

    @staticmethod
    def _name(line: dict[str, Any] | None, result=None) -> str:
        if result is not None and result.product_name:
            return result.product_name
        if line:
            return line.get("product_name") or line.get("product_mention") or "item"
        return "item"

    def _clarification(self, issue: Issue, lines: dict[str, dict], results: dict, alternatives: dict) -> Clarification:
        line = lines.get(issue.line_id or "")
        result = results.get(issue.line_id or "")
        name = self._name(line, result)
        mention = (line or {}).get("product_mention") or name
        code = issue.code
        c = Clarification(id=issue.key, type=code.value, question=issue.message, line_id=issue.line_id)

        if code == IssueCode.PRODUCT_AMBIGUOUS:
            c.options = [{"product_id": o["product_id"], "product_name": o["product_name"], "unit": o.get("unit")}
                         for o in (line or {}).get("candidates", [])[:5]]
            listed = "\n".join(f"{n}. {o['product_name']}" for n, o in enumerate(c.options, 1))
            c.question = f"'{mention}' mein kaunsa chahiye?\n{listed}\n(Number ya naam likhein.)"
        elif code == IssueCode.PRODUCT_UNRESOLVED:
            c.options = [{"product_id": o["product_id"], "product_name": o["product_name"], "unit": o.get("unit")}
                         for o in (line or {}).get("candidates", [])[:3]]
            hint = ("\nKya aapka matlab inme se koi hai?\n" + "\n".join(
                f"{n}. {o['product_name']}" for n, o in enumerate(c.options, 1))) if c.options else ""
            c.question = f"'{mention}' hamari list mein nahi mila.{hint}\nKripya product ka naam dobara batayein."
        elif code == IssueCode.PRODUCT_NOT_FOUND:
            c.question = "Ek product hamari list mein nahi mila. Kripya dobara batayein."
        elif code == IssueCode.PRODUCT_INACTIVE:
            c.question = f"{name} abhi available nahi hai. Iski jagah kya bhejein?"
        elif code == IssueCode.DUPLICATE_PRODUCT:
            c.question = f"{name} do baar likha hai. Total kitna chahiye?"
        elif code == IssueCode.QUANTITY_MISSING:
            unit = (result.product_unit if result else None) or ""
            c.question = f"{name} kitna chahiye{(' (' + unit + ')') if unit else ''}?"
        elif code == IssueCode.QUANTITY_INVALID:
            c.question = f"{name} ki quantity sahi nahi lagi. Kitna chahiye?"
        elif code == IssueCode.QUANTITY_NOT_WHOLE:
            c.question = f"{name} poore {issue.details.get('unit')} mein hi milta hai. Kitne {issue.details.get('unit')} bhejein?"
        elif code == IssueCode.QUANTITY_TOO_LARGE:
            c.question = f"{name}: {issue.details.get('quantity')} bahut zyada hai. Kripya quantity confirm karein."
        elif code == IssueCode.UNIT_CONVERSION_UNDEFINED:
            unit = issue.details.get("product_unit")
            c.question = (f"{name} {unit} mein milta hai, {issue.details.get('requested_unit')} mein nahi. "
                          f"Kitne {unit} bhejein?")
        elif code in STOCK_CODES:
            available = Decimal(issue.details.get("available", "0"))
            unit = result.product_unit if result else ""
            if canonical_unit(unit) in COUNTABLE_UNITS:
                available = available.to_integral_value(rounding=ROUND_FLOOR)
            subs = alternatives.get(issue.line_id or "", [])
            c.options = [{"product_id": s["product_id"], "product_name": s["product_name"], "unit": s.get("unit")} for s in subs]
            requested = qty(issue.details.get("requested"))
            if available > 0:
                c.proposed_quantity = qty(available)
                c.accepts_yes = True
                c.question = (f"{name}: {requested} {unit} available nahi hain. Sirf {qty(available)} available hain. "
                              f"Kya {qty(available)} bhej du?")
            else:
                c.question = f"{name} abhi stock mein nahi hai."
                if len(subs) == 1:
                    c.accepts_yes = True
            if subs:
                listed = ", ".join(s["product_name"] for s in subs)
                c.question += f" Iski jagah {listed} available hai." + (" Chalega?" if available <= 0 else "")
        elif code == IssueCode.PRICE_CHANGED_SINCE_LAST_ORDER:
            c.accepts_yes = True
            c.question = (f"{name} ka rate pichli baar {money(issue.details.get('previous_price'))} tha, "
                          f"ab {money(issue.details.get('current_price'))} hai. Kya naye rate pe bhej du?")
        elif code == IssueCode.DUPLICATE_ORDER:
            c.accepts_yes = True
            c.question = (f"Yahi order ({issue.details.get('order_number')}) abhi kuch der pehle place hua tha. "
                          "Kya dobara bhejna hai?")
        elif code == IssueCode.NO_ITEMS:
            c.question = "Kya bhejna hai? Product aur quantity likhein (jaise: 2 carton Maggi)."
        return c

    @staticmethod
    def _summary(report: ValidationReport, *, credit: bool) -> str:
        rows = []
        for n, r in enumerate(report.lines, 1):
            rows.append(f"{n}. {r.product_name} — {qty(r.quantity)} {r.product_unit} x {money(r.unit_price)} = {money(r.subtotal)}")
        text = "Aapka order:\n" + "\n".join(rows) + f"\nTotal: {money(report.total_amount)}"
        if credit:
            text += "\nYe order approval ke baad confirm hoga."
        return text + "\nConfirm karne ke liye 'haan' likhein."


_CONFIRMABLE = (DecisionOutcome.READY_FOR_CONFIRMATION, DecisionOutcome.CREDIT_LIMIT_EXCEEDED)
_HANDOFF_REPLY = "Aapka message hamari team ko bhej diya gaya hai. Woh jaldi aapse sampark karenge."


def check_decision(report: ValidationReport, decision: Decision) -> list[str]:
    """
    Invariants every decision must satisfy against its validation report.
    A violation means a bug or tampered input; the caller replaces the
    decision with a human handoff instead of acting on it.
    """
    problems: list[str] = []
    outcome = decision.outcome
    if outcome in _CONFIRMABLE:
        if not report.is_orderable:
            problems.append("confirmable decision with open issues")
        if not report.lines:
            problems.append("confirmable decision without lines")
        for line in report.lines:
            if line.product_id is None or line.quantity is None or line.quantity <= 0:
                problems.append("confirmable decision with an incomplete line")
            elif line.unit_price is None or line.unit_price < 0 or line.subtotal is None:
                problems.append("confirmable decision with an unpriced line")
            elif line.subtotal != (line.unit_price * line.quantity).quantize(line.subtotal):
                problems.append("line subtotal does not match price x quantity")
        subtotals = [line.subtotal for line in report.lines]
        if report.total_amount is None or None in subtotals or report.total_amount != sum(subtotals, Decimal("0")):
            problems.append("total does not match the line subtotals")
        if (outcome == DecisionOutcome.CREDIT_LIMIT_EXCEEDED) != report.credit_limit_exceeded:
            problems.append("credit outcome does not match the credit check")
    elif outcome == DecisionOutcome.NEEDS_CLARIFICATION and not decision.clarifications:
        problems.append("clarification decision without a question")
    elif outcome in (DecisionOutcome.OUT_OF_STOCK, DecisionOutcome.ALTERNATIVE_AVAILABLE) \
            and not report.has(*STOCK_CODES):
        problems.append("stock decision without a stock issue")
    return sorted(set(problems))


def handoff_decision(warnings: list[dict[str, Any]] | None = None) -> Decision:
    return Decision(DecisionOutcome.HUMAN_HANDOFF, [], warnings or [], _HANDOFF_REPLY)
