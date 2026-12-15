from fastapi import FastAPI

from src.api.v1.distributor import router as distributor_router
from src.api.v1.categories import router as categories_router
from src.api.v1.inventory import router as inventory_router
from src.api.v1.products import router as products_router
from src.api.v1.retailer_pricing import router as retailer_pricing_router
from src.api.v1.retailers import router as retailers_router

app = FastAPI(
    title="VyapaarSaathi API",
    version="0.1.0",
)

app.include_router(
    distributor_router,
    prefix="/api/v1",
)

app.include_router(
    retailers_router,
    prefix="/api/v1",
)

app.include_router(
    categories_router,
    prefix="/api/v1",
)

app.include_router(
    products_router,
    prefix="/api/v1",
)

app.include_router(
    inventory_router,
    prefix="/api/v1",
)

app.include_router(
    retailer_pricing_router,
    prefix="/api/v1",
)


@app.get("/health")
def health_check():
    return {"status": "healthy"}