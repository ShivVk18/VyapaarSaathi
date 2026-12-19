"""
Notification texts, in English, Hindi and Hinglish. Kept apart from the code
that decides what to send (services.notification_service): change wording
here, not there.

A template is keyed by (NotificationType, variant). Placeholders are
filled from a context built from current database state; render() refuses
to send a text with a missing placeholder. Texts never include internal
ids, error details or credit limits.

Retailer-facing texts go out over WhatsApp as free text. Kipps.AI documents
template sends only (pre-approved WhatsApp templates), so with
MESSAGING_PROVIDER=kipps these are stored and marked UNSUPPORTED (quotations
and follow-ups are sent with their approved template instead); see
src/integrations/kipps/adapter.py and src/services/quotation_texts.py.
"""

from decimal import ROUND_HALF_UP, Decimal
from string import Formatter
from typing import Any

from src.models.notification import NotificationLanguage as L
from src.models.notification import NotificationType as T
from src.models.order import OrderStatus as S


class TemplateError(Exception):
    """No template, or a placeholder without a value."""


DEFAULT = "default"
REMINDER = "reminder"
PROCESSING_OVERDUE = "processing_overdue"
DUE_SOON = "due_soon"
OVERDUE = "overdue"


TITLES: dict[tuple[T, str], str] = {
    (T.ORDER_CONFIRMED, DEFAULT): "Order confirmed",
    (T.ORDER_STATUS_UPDATED, DEFAULT): "Order status updated",
    (T.ORDER_STATUS_UPDATED, PROCESSING_OVERDUE): "Order waiting to be processed",
    (T.ORDER_REJECTED, DEFAULT): "Order rejected",
    (T.APPROVAL_REQUIRED, DEFAULT): "Approval required",
    (T.APPROVAL_REQUIRED, REMINDER): "Approval still pending",
    (T.CREDIT_LIMIT_EXCEEDED, DEFAULT): "Credit limit exceeded: approval required",
    (T.STOCK_EXCEPTION, DEFAULT): "Stock exception",
    (T.STAFF_HANDOFF_REQUIRED, DEFAULT): "Conversation needs a person",
    (T.STAFF_HANDOFF_REQUIRED, REMINDER): "Conversation still waiting for a person",
    (T.PAYMENT_REMINDER, DUE_SOON): "Payment due reminder",
    (T.PAYMENT_REMINDER, OVERDUE): "Overdue payment reminder",
    (T.QUOTATION_FOLLOWUP, DEFAULT): "Quotation follow-up",
    (T.QUOTATION_ACCEPTED, DEFAULT): "Quotation accepted: confirm the order",
    (T.QUOTATION_NEEDS_ATTENTION, DEFAULT): "Quotation needs attention",
}


TEMPLATES: dict[tuple[T, str], dict[L, str]] = {
    # --- retailer (WhatsApp) -------------------------------------------------------
    (T.ORDER_CONFIRMED, DEFAULT): {
        L.EN: "{business_name}: your order {order_number} for {amount} is confirmed. Thank you!",
        L.HI: "{business_name}: आपका ऑर्डर {order_number} ({amount}) कन्फर्म हो गया है। धन्यवाद!",
        L.HINGLISH: "{business_name}: aapka order {order_number} ({amount}) confirm ho gaya hai. Dhanyavaad!",
    },
    (T.ORDER_STATUS_UPDATED, DEFAULT): {
        L.EN: "{business_name}: your order {order_number} is now {status}.",
        L.HI: "{business_name}: आपका ऑर्डर {order_number} अब {status} है।",
        L.HINGLISH: "{business_name}: aapka order {order_number} ab {status} hai.",
    },
    (T.ORDER_REJECTED, DEFAULT): {
        L.EN: "{business_name}: sorry, we could not accept your order {order_number}. "
              "Please contact us for details.",
        L.HI: "{business_name}: क्षमा करें, आपका ऑर्डर {order_number} स्वीकार नहीं हो सका। "
              "जानकारी के लिए हमसे संपर्क करें।",
        L.HINGLISH: "{business_name}: maaf kijiye, aapka order {order_number} accept nahi ho saka. "
                    "Details ke liye humse contact karein.",
    },
    (T.PAYMENT_REMINDER, DUE_SOON): {
        L.EN: "{business_name}: a gentle reminder that payment of {amount} for order {order_number} "
              "is due on {due_date}.",
        L.HI: "{business_name}: याद दिलाना था कि ऑर्डर {order_number} का {amount} भुगतान {due_date} "
              "तक देय है।",
        L.HINGLISH: "{business_name}: yaad dilana tha ki order {order_number} ka {amount} payment "
                    "{due_date} tak due hai.",
    },
    (T.PAYMENT_REMINDER, OVERDUE): {
        L.EN: "{business_name}: payment of {amount} for order {order_number} was due on {due_date}. "
              "Please pay at your earliest convenience. Ignore this if already paid.",
        L.HI: "{business_name}: ऑर्डर {order_number} का {amount} भुगतान {due_date} को देय था। "
              "कृपया जल्द भुगतान करें। अगर भुगतान कर दिया है तो इसे अनदेखा करें।",
        L.HINGLISH: "{business_name}: order {order_number} ka {amount} payment {due_date} ko due tha. "
                    "Kripya jaldi payment karein. Agar payment ho gaya hai to ise ignore karein.",
    },
    (T.QUOTATION_FOLLOWUP, DEFAULT): {
        L.EN: "{business_name}: hello {retailer_name}, your quotation {quotation_number} ({items}, total {amount}) "
              "is valid until {valid_until}. Reply 'yes' to order, or 'no' if you do not need it.",
        L.HI: "{business_name}: नमस्ते {retailer_name}, आपकी कोटेशन {quotation_number} ({items}, कुल {amount}) "
              "{valid_until} तक मान्य है। ऑर्डर के लिए 'हाँ' लिखें, नहीं चाहिए तो 'नहीं' लिखें।",
        L.HINGLISH: "{business_name}: namaste {retailer_name}, aapki quotation {quotation_number} ({items}, "
                    "total {amount}) {valid_until} tak valid hai. Order ke liye 'haan' likhein, nahi chahiye "
                    "to 'nahi' likhein.",
    },
    # --- staff (in-app) -----------------------------------------------------------------
    (T.APPROVAL_REQUIRED, DEFAULT): {
        L.EN: "Order {order_number} from {retailer_name} ({amount}) needs approval: {reason}",
        L.HI: "{retailer_name} का ऑर्डर {order_number} ({amount}) अनुमोदन की प्रतीक्षा में है: {reason}",
        L.HINGLISH: "{retailer_name} ka order {order_number} ({amount}) approval ka wait kar raha hai: {reason}",
    },
    (T.APPROVAL_REQUIRED, REMINDER): {
        L.EN: "Reminder: order {order_number} from {retailer_name} ({amount}) is still waiting for approval.",
        L.HI: "याद दिलाना: {retailer_name} का ऑर्डर {order_number} ({amount}) अभी भी अनुमोदन की "
              "प्रतीक्षा में है।",
        L.HINGLISH: "Reminder: {retailer_name} ka order {order_number} ({amount}) abhi bhi approval ka "
                    "wait kar raha hai.",
    },
    (T.CREDIT_LIMIT_EXCEEDED, DEFAULT): {
        L.EN: "Order {order_number} from {retailer_name} ({amount}) exceeds the credit limit and "
              "needs approval.",
        L.HI: "{retailer_name} का ऑर्डर {order_number} ({amount}) क्रेडिट लिमिट से ऊपर है, "
              "अनुमोदन चाहिए।",
        L.HINGLISH: "{retailer_name} ka order {order_number} ({amount}) credit limit se upar hai, "
                    "approval chahiye.",
    },
    (T.ORDER_STATUS_UPDATED, PROCESSING_OVERDUE): {
        L.EN: "Order {order_number} from {retailer_name} was confirmed on {confirmed_on} and has not "
              "been processed yet.",
        L.HI: "{retailer_name} का ऑर्डर {order_number} {confirmed_on} को कन्फर्म हुआ था और अभी तक "
              "प्रोसेस नहीं हुआ है।",
        L.HINGLISH: "{retailer_name} ka order {order_number} {confirmed_on} ko confirm hua tha aur abhi "
                    "tak process nahi hua hai.",
    },
    (T.QUOTATION_ACCEPTED, DEFAULT): {
        L.EN: "{retailer_name} accepted quotation {quotation_number} ({amount}). Order {order_number} is waiting "
              "for your confirmation.",
        L.HI: "{retailer_name} ने कोटेशन {quotation_number} ({amount}) स्वीकार की। ऑर्डर {order_number} आपकी "
              "पुष्टि की प्रतीक्षा में है।",
        L.HINGLISH: "{retailer_name} ne quotation {quotation_number} ({amount}) accept ki. Order {order_number} "
                    "aapke confirmation ka wait kar raha hai.",
    },
    (T.QUOTATION_NEEDS_ATTENTION, DEFAULT): {
        L.EN: "Quotation {quotation_number} for {retailer_name} ({amount}) needs attention: {reason}",
        L.HI: "{retailer_name} की कोटेशन {quotation_number} ({amount}) पर ध्यान दें: {reason}",
        L.HINGLISH: "{retailer_name} ki quotation {quotation_number} ({amount}) par dhyan dein: {reason}",
    },
    (T.STOCK_EXCEPTION, DEFAULT): {
        L.EN: "{retailer_name} asked for items that are out of stock. Check the conversation.",
        L.HI: "{retailer_name} ने ऐसे आइटम माँगे जो स्टॉक में नहीं हैं। बातचीत देखें।",
        L.HINGLISH: "{retailer_name} ne aise items maange jo stock mein nahi hain. Conversation dekhein.",
    },
    (T.STAFF_HANDOFF_REQUIRED, DEFAULT): {
        L.EN: "The conversation with {retailer_name} needs a person: {reason}",
        L.HI: "{retailer_name} के साथ बातचीत में किसी व्यक्ति की ज़रूरत है: {reason}",
        L.HINGLISH: "{retailer_name} ke saath conversation mein kisi person ki zaroorat hai: {reason}",
    },
    (T.STAFF_HANDOFF_REQUIRED, REMINDER): {
        L.EN: "Reminder: the conversation with {retailer_name} is still waiting for a person.",
        L.HI: "याद दिलाना: {retailer_name} के साथ बातचीत अभी भी किसी व्यक्ति की प्रतीक्षा में है।",
        L.HINGLISH: "Reminder: {retailer_name} ke saath conversation abhi bhi kisi person ka wait kar "
                    "rahi hai.",
    },
}


STATUS_LABELS: dict[S, dict[L, str]] = {
    S.CONFIRMED: {L.EN: "confirmed", L.HI: "कन्फर्म", L.HINGLISH: "confirm"},
    S.PROCESSING: {L.EN: "being packed", L.HI: "तैयार हो रहा", L.HINGLISH: "pack ho raha"},
    S.DISPATCHED: {L.EN: "dispatched", L.HI: "रवाना", L.HINGLISH: "dispatch ho gaya"},
    S.DELIVERED: {L.EN: "delivered", L.HI: "डिलीवर", L.HINGLISH: "deliver ho gaya"},
    S.CANCELLED: {L.EN: "cancelled", L.HI: "रद्द", L.HINGLISH: "cancel ho gaya"},
}


def format_inr(amount: Decimal | str | int) -> str:
    """Rupees with Indian digit grouping: 1234567.5 -> ₹12,34,567.50."""
    value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sign = "-" if value < 0 else ""
    whole, fraction = f"{abs(value):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"{sign}₹{whole}.{fraction}"


def status_label(status: S | str, language: L) -> str:
    status = S(status)
    return STATUS_LABELS.get(status, {}).get(language) or status.value.replace("_", " ").lower()


def title(notification_type: T, variant: str = DEFAULT) -> str:
    return TITLES.get((notification_type, variant), notification_type.value.replace("_", " ").title())


def placeholders(template: str) -> set[str]:
    return {name for _, name, _, _ in Formatter().parse(template) if name}


def render(notification_type: T, language: L, context: dict[str, Any], variant: str = DEFAULT) -> str:
    texts = TEMPLATES.get((notification_type, variant))
    if texts is None:
        raise TemplateError(f"no template for {notification_type.value}/{variant}")
    template = texts.get(language) or texts[L.EN]
    missing = placeholders(template) - {k for k, v in context.items() if v is not None and v != ""}
    if missing:
        raise TemplateError(f"missing values for {sorted(missing)} in {notification_type.value}/{variant}")
    return template.format_map({k: str(v) for k, v in context.items()})
