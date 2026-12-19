"""
Initial event handlers. They log the fact and return an outcome that is
stored on the handler receipt. There are no external integrations yet;
these are where notifications (e.g. a WhatsApp confirmation to the
retailer) will plug in, using event.id as their idempotency key.
"""

import logging

from sqlmodel import Session

from src.events.registry import EventEnvelope, default_registry


logger = logging.getLogger("vyapaar.events")


def _log(event: EventEnvelope, message: str, **fields) -> dict:
    logger.info(
        "%s [event=%s distributor=%s correlation=%s] %s",
        event.event_type, event.id, event.distributor_id, event.correlation_id, message,
    )
    return {"logged": message, **fields}


@default_registry.register
class OrderCreatedHandler:
    name = "order_created_logger"
    event_types = ("order.created",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        return _log(event, f"Order {p.get('order_number')} created",
                    item_count=len(p.get("items", [])))


@default_registry.register
class OrderConfirmedHandler:
    name = "order_confirmed_logger"
    event_types = ("order.confirmed",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        return _log(event, f"Order {p.get('order_number')} confirmed via {p.get('confirmed_via')}")


@default_registry.register
class OrderCancelledHandler:
    name = "order_cancelled_logger"
    event_types = ("order.cancelled",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        return _log(event, f"Order {p.get('order_number')} cancelled",
                    stock_released=p.get("stock_released"))


@default_registry.register
class InventoryAdjustedHandler:
    name = "inventory_adjusted_logger"
    event_types = ("inventory.adjusted",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        return _log(event, f"Product {p.get('product_id')} changed by {p.get('quantity_delta')}",
                    available_quantity=p.get("available_quantity"))


@default_registry.register
class ConversationHandoffHandler:
    name = "conversation_handoff_logger"
    event_types = ("conversation.handoff_requested",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        return _log(event, f"Conversation {p.get('conversation_id')} handed to "
                           f"user {p.get('assigned_user_id')}")


@default_registry.register
class ConversationEscalatedHandler:
    """
    Staff notification for conversations the AI handed to a person. There is
    no email/SMS integration yet; the event is logged here and listed on the
    dashboard (conversations in NEEDS_HUMAN). Kipps.AI's own "Assign to Human
    Agent" function is internal to its agent and has no documented API.
    """

    name = "conversation_escalated_logger"
    event_types = ("conversation.escalated_to_human",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        return _log(event, f"Conversation {p.get('conversation_id')} needs a person: {p.get('reason')}")


@default_registry.register
class UnknownSenderHandler:
    name = "webhook_unknown_sender_logger"
    event_types = ("webhook.unknown_sender",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        return _log(event, f"Message from unregistered number ending {p.get('phone_last4')}")


# Registers the WhatsApp delivery handler (message.outbound_queued).
import src.services.outbound_message_service  # noqa: E402,F401
# Registers the notification and reminder schedulers (and, through them, the job handlers).
import src.events.notification_handlers  # noqa: E402,F401
# Registers the sales workflow (quotations, follow-ups, CMS sync).
import src.events.sales_handlers  # noqa: E402,F401
