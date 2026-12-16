from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlmodel import Session, select

from src.api.v1.errors import commit_or_409
from src.core.database import get_session
from src.core.permissions import P
from src.core.security import get_current_distributor, require_permissions
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.product import Product
from src.models.retailer import Retailer
from src.models.retailer_pricing import RetailerPricing
from src.schemas.retailer_pricing import (
    EffectivePriceRead,
    RetailerPricingCreate,
    RetailerPricingRead,
    RetailerPricingUpdate,
)
from src.services.pricing_service import get_effective_price


router = APIRouter(
    prefix="/retailer-pricing",
    tags=["Retailer Pricing"],
)

DUPLICATE_PRICING = {
    "uq_retailer_product_price": (
        "A price for this retailer and product already exists; "
        "update it with PATCH instead"
    ),
}


def _get_owned(session: Session, model, distributor_id: UUID, obj_id: UUID):
    """Return the row if it belongs to the current distributor, else None."""
    statement = select(model).where(
        model.id == obj_id,
        model.distributor_id == distributor_id,
    )
    return session.exec(statement).first()


def _not_found(detail: str, status_code: int = status.HTTP_404_NOT_FOUND):
    # Same response for "missing" and "other tenant's" to avoid leaking existence.
    return HTTPException(status_code=status_code, detail=detail)


def _get_scoped_pricing(
    session: Session,
    distributor_id: UUID,
    pricing_id: UUID,
) -> RetailerPricing:
    pricing = _get_owned(session, RetailerPricing, distributor_id, pricing_id)
    if not pricing:
        raise _not_found("Retailer pricing not found")
    return pricing


@router.post(
    "/",
    response_model=RetailerPricingRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permissions(P.PRICING_WRITE))],
)
def create_retailer_pricing(
    pricing_in: RetailerPricingCreate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    unprocessable = status.HTTP_422_UNPROCESSABLE_CONTENT

    retailer = _get_owned(session, Retailer, distributor.id, pricing_in.retailer_id)
    if not retailer:
        raise _not_found("Retailer not found", unprocessable)
    if not retailer.is_active:
        raise HTTPException(status_code=unprocessable, detail="Retailer is inactive")

    product = _get_owned(session, Product, distributor.id, pricing_in.product_id)
    if not product:
        raise _not_found("Product not found", unprocessable)
    if not product.is_active:
        raise HTTPException(status_code=unprocessable, detail="Product is inactive")

    pricing = RetailerPricing(
        **pricing_in.model_dump(),
        distributor_id=distributor.id,
    )

    session.add(pricing)
    # An existing record is never overwritten: a duplicate is a 409.
    commit_or_409(session, DUPLICATE_PRICING)
    session.refresh(pricing)

    return pricing


@router.get("/", response_model=list[RetailerPricingRead], dependencies=[Depends(require_permissions(P.PRICING_READ))])
def list_retailer_pricing(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    product_id: UUID | None = Query(default=None),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    statement = select(RetailerPricing).where(
        RetailerPricing.distributor_id == distributor.id
    )

    if product_id is not None:
        statement = statement.where(RetailerPricing.product_id == product_id)

    statement = (
        statement.order_by(RetailerPricing.created_at, RetailerPricing.id)
        .offset(skip)
        .limit(limit)
    )

    return session.exec(statement).all()


@router.get("/effective", response_model=EffectivePriceRead, dependencies=[Depends(require_permissions(P.PRICING_READ))])
def get_effective_retailer_price(
    retailer_id: UUID,
    product_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """
    The price this retailer pays for this product: their specific price if
    one exists, otherwise the product's base_price.
    """
    if not _get_owned(session, Retailer, distributor.id, retailer_id):
        raise _not_found("Retailer not found")

    product = _get_owned(session, Product, distributor.id, product_id)
    if not product:
        raise _not_found("Product not found")

    price, source = get_effective_price(session, retailer_id, product)

    return EffectivePriceRead(
        retailer_id=retailer_id,
        product_id=product_id,
        price=price,
        source=source,
    )


@router.get("/retailer/{retailer_id}", response_model=list[RetailerPricingRead], dependencies=[Depends(require_permissions(P.PRICING_READ))])
def list_pricing_for_retailer(
    retailer_id: UUID,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    if not _get_owned(session, Retailer, distributor.id, retailer_id):
        raise _not_found("Retailer not found")

    statement = (
        select(RetailerPricing)
        .where(
            RetailerPricing.distributor_id == distributor.id,
            RetailerPricing.retailer_id == retailer_id,
        )
        .order_by(RetailerPricing.created_at, RetailerPricing.id)
        .offset(skip)
        .limit(limit)
    )

    return session.exec(statement).all()


@router.get("/{pricing_id}", response_model=RetailerPricingRead, dependencies=[Depends(require_permissions(P.PRICING_READ))])
def get_retailer_pricing(
    pricing_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return _get_scoped_pricing(session, distributor.id, pricing_id)


@router.patch("/{pricing_id}", response_model=RetailerPricingRead, dependencies=[Depends(require_permissions(P.PRICING_WRITE))])
def update_retailer_pricing(
    pricing_id: UUID,
    pricing_in: RetailerPricingUpdate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    pricing = _get_scoped_pricing(session, distributor.id, pricing_id)

    pricing.price = pricing_in.price
    pricing.updated_at = utc_now()

    session.add(pricing)
    session.commit()
    session.refresh(pricing)

    return pricing


@router.delete("/{pricing_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_permissions(P.PRICING_WRITE))])
def delete_retailer_pricing(
    pricing_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """
    Removes the retailer-specific price (a real delete: the table has no
    is_active column). The retailer then pays the product's base_price.
    """
    pricing = _get_scoped_pricing(session, distributor.id, pricing_id)

    session.delete(pricing)
    session.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)
