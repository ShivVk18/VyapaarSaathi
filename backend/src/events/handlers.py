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
