from fastapi import FastAPI

from src.api.v1.distributor import router as distributor_router

app = FastAPI(
    title="VyapaarSaathi API",
    version="0.1.0",
)

app.include_router(
    distributor_router,
    prefix="/api/v1",
)


@app.get("/health")
def health_check():
    return {"status": "healthy"}