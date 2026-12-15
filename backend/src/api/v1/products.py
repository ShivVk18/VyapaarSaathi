from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlmodel import Session, select

from src.api.v1.errors import commit_or_409
from src.core.database import get_session
from src.core.security import get_current_distributor
from src.models.base import utc_now
from src.models.category import Category
from src.models.distributor import Distributor
from src.models.product import Product
from src.schemas.product import ProductCreate, ProductRead, ProductUpdate


router = APIRouter(
    prefix="/products",
    tags=["Products"],
)

DUPLICATE_SKU = {
    "uq_product_distributor_sku": "A product with this SKU already exists",
}


def _get_scoped_product(
    session: Session,
    distributor_id: UUID,
    product_id: UUID,
) -> Product:
    """Fetch a product only if it belongs to the current distributor."""
    statement = select(Product).where(
        Product.id == product_id,
        Product.distributor_id == distributor_id,
    )
    product = session.exec(statement).first()

    if not product:
        # Same 404 for "missing" and "other tenant's" to avoid leaking existence.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )

    return product


def _require_active_category(
    session: Session,
    distributor_id: UUID,
    category_id: UUID,
) -> None:
    """
    The category must belong to this distributor and be active. The row is
    locked FOR SHARE so it cannot be deactivated before this transaction commits.
    """
    statement = (
        select(Category)
        .where(
            Category.id == category_id,
            Category.distributor_id == distributor_id,
        )
        .with_for_update(read=True)
    )
    category = session.exec(statement).first()

    if not category:
        # Another tenant's category is reported exactly like a missing one.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Category not found",
        )

    if not category.is_active:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Category is inactive",
        )


@router.post("/", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
def create_product(
    product_in: ProductCreate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    _require_active_category(session, distributor.id, product_in.category_id)

    product = Product(
        **product_in.model_dump(),
        distributor_id=distributor.id,
    )

    session.add(product)
    commit_or_409(session, DUPLICATE_SKU)
    session.refresh(product)

    return product


@router.get("/", response_model=list[ProductRead])
def list_products(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    category_id: UUID | None = Query(default=None),
    include_inactive: bool = Query(default=False),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    statement = select(Product).where(Product.distributor_id == distributor.id)

    if category_id is not None:
        statement = statement.where(Product.category_id == category_id)

    if not include_inactive:
        statement = statement.where(Product.is_active == True)  # noqa: E712

    statement = (
        statement.order_by(Product.created_at, Product.id)
        .offset(skip)
        .limit(limit)
    )

    return session.exec(statement).all()


@router.get("/{product_id}", response_model=ProductRead)
def get_product(
    product_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return _get_scoped_product(session, distributor.id, product_id)


@router.patch("/{product_id}", response_model=ProductRead)
def update_product(
    product_id: UUID,
    product_in: ProductUpdate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    product = _get_scoped_product(session, distributor.id, product_id)

    updates = product_in.model_dump(exclude_unset=True)
    if not updates:
        return product

    # Moving a product counts as the new category "receiving" it.
    new_category_id = updates.get("category_id")
    if new_category_id is not None and new_category_id != product.category_id:
        _require_active_category(session, distributor.id, new_category_id)

    product.sqlmodel_update(updates)
    product.updated_at = utc_now()

    session.add(product)
    commit_or_409(session, DUPLICATE_SKU)
    session.refresh(product)

    return product


@router.delete("/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product(
    product_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """Soft delete: marks the product inactive; the row is kept."""
    product = _get_scoped_product(session, distributor.id, product_id)

    if product.is_active:
        product.is_active = False
        product.updated_at = utc_now()
        session.add(product)
        session.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)
