from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlmodel import Session, select

from src.api.v1.errors import commit_or_409
from src.core.database import get_session
from src.core.permissions import P
from src.core.security import get_current_distributor, require_permissions
from src.models.base import utc_now
from src.models.category import Category
from src.models.distributor import Distributor
from src.schemas.category import CategoryCreate, CategoryRead, CategoryUpdate


router = APIRouter(
    prefix="/categories",
    tags=["Categories"],
)

DUPLICATE_NAME = {
    "uq_category_distributor_name": "A category with this name already exists",
}


def _get_scoped_category(
    session: Session,
    distributor_id: UUID,
    category_id: UUID,
) -> Category:
    """Fetch a category only if it belongs to the current distributor."""
    statement = select(Category).where(
        Category.id == category_id,
        Category.distributor_id == distributor_id,
    )
    category = session.exec(statement).first()

    if not category:
        # Same 404 for "missing" and "other tenant's" to avoid leaking existence.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found",
        )

    return category


@router.post("/", response_model=CategoryRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permissions(P.CATALOG_WRITE))])
def create_category(
    category_in: CategoryCreate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    category = Category(
        **category_in.model_dump(),
        distributor_id=distributor.id,
    )

    session.add(category)
    commit_or_409(session, DUPLICATE_NAME)
    session.refresh(category)

    return category


@router.get("/", response_model=list[CategoryRead], dependencies=[Depends(require_permissions(P.CATALOG_READ))])
def list_categories(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    include_inactive: bool = Query(default=False),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    statement = select(Category).where(Category.distributor_id == distributor.id)

    if not include_inactive:
        statement = statement.where(Category.is_active == True)  # noqa: E712

    statement = (
        statement.order_by(Category.created_at, Category.id)
        .offset(skip)
        .limit(limit)
    )

    return session.exec(statement).all()


@router.get("/{category_id}", response_model=CategoryRead, dependencies=[Depends(require_permissions(P.CATALOG_READ))])
def get_category(
    category_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return _get_scoped_category(session, distributor.id, category_id)


@router.patch("/{category_id}", response_model=CategoryRead, dependencies=[Depends(require_permissions(P.CATALOG_WRITE))])
def update_category(
    category_id: UUID,
    category_in: CategoryUpdate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    category = _get_scoped_category(session, distributor.id, category_id)

    updates = category_in.model_dump(exclude_unset=True)
    if not updates:
        return category

    category.sqlmodel_update(updates)
    category.updated_at = utc_now()

    session.add(category)
    commit_or_409(session, DUPLICATE_NAME)
    session.refresh(category)

    return category


@router.delete("/{category_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_permissions(P.CATALOG_WRITE))])
def delete_category(
    category_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """
    Soft delete: marks the category inactive; the row is kept. Existing
    products stay as they are, but no new products can be added to it.
    """
    category = _get_scoped_category(session, distributor.id, category_id)

    if category.is_active:
        category.is_active = False
        category.updated_at = utc_now()
        session.add(category)
        session.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)
