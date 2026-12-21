from fastapi import FastAPI

from src.api.v1.ai import router as ai_router
from src.api.v1.approvals import router as approvals_router
from src.api.v1.auth import router as auth_router
from src.api.v1.automation import router as automation_router
from src.api.v1.categories import router as categories_router
from src.api.v1.conversations import router as conversations_router
from src.api.v1.credit_ledger import router as credit_ledger_router
from src.api.v1.dashboard import router as dashboard_router
from src.api.v1.distributor import router as distributor_router
from src.api.v1.errors import service_error_handler
from src.api.v1.inventory import router as inventory_router
from src.api.v1.messages import router as messages_router
from src.api.v1.notifications import jobs_router, notifications_router, reminders_router, settings_router
from src.api.v1.observability import audit_router, events_router, outbox_router
from src.api.v1.orders import router as orders_router
from src.api.v1.products import router as products_router
from src.api.v1.quotations import inquiries_router, router as quotations_router
from src.api.v1.retailer_pricing import router as retailer_pricing_router
from src.api.v1.retailers import router as retailers_router
from src.api.v1.stock_movements import router as stock_movements_router
from src.api.v1.voice import router as voice_router
from src.core.request_context import RequestContextMiddleware
from src.services.exceptions import ServiceError
from src.webhooks.router import router as webhooks_router

app = FastAPI(
    title="VyapaarSaathi API",
    version="0.1.0",
)

app.add_exception_handler(ServiceError, service_error_handler)
app.add_middleware(RequestContextMiddleware)

for router in (
    auth_router,
    distributor_router,
    retailers_router,
    categories_router,
    products_router,
    inventory_router,
    retailer_pricing_router,
    orders_router,
    quotations_router,
    inquiries_router,
    stock_movements_router,
    credit_ledger_router,
    approvals_router,
    conversations_router,
    messages_router,
    ai_router,
    webhooks_router,
    audit_router,
    events_router,
    outbox_router,
    jobs_router,
    reminders_router,
    notifications_router,
    settings_router,
    dashboard_router,
    automation_router,
    voice_router,
):
    app.include_router(router, prefix="/api/v1")


@app.get("/health")
def health_check():
    return {"status": "healthy"}
