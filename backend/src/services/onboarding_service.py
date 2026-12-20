"""
Onboarding: create a distributor with its first OWNER (by public registration
or the operator CLI in src/cli.py), add a user to an existing distributor, and
the progress of the dashboard's setup wizard.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.database import atomic
from src.core.passwords import hash_password, password_problems
from src.core.request_context import Actor
from src.integrations.phone import InvalidPhoneNumber, normalize_phone, stored_forms
from src.models.audit_log import ActorType
from src.models.base import utc_now
from src.models.distributor import Distributor, OnboardingStatus, OnboardingStep
from src.models.inventory import Inventory
from src.models.notification import NotificationSettings
from src.models.product import Product
from src.models.retailer import Retailer
from src.models.user import User, UserRole
from src.services import whatsapp_channel_service
from src.services.audit_service import audit, record_audit_event, snapshot
from src.services.exceptions import ConflictError, InvalidInputError, NotFoundError


def _check_password(password: str, email: str, name: str) -> None:
    problems = password_problems(password, email=email, name=name)
    if problems:
        raise InvalidInputError("WEAK_PASSWORD", "Password does not meet the policy", reasons=problems)


def _new_user(session: Session, distributor_id: UUID, *, name: str, email: str,
              password: str, role: UserRole) -> User:
    email = email.strip()
    exists = session.exec(
        select(User.id).where(User.distributor_id == distributor_id,
                              func.lower(User.email) == email.lower())
    ).first()
    if exists:
        raise ConflictError("EMAIL_TAKEN", "A user with this e-mail already exists for this distributor")
    _check_password(password, email, name)
    user = User(distributor_id=distributor_id, name=name.strip(), email=email,
                password_hash=hash_password(password), role=role)
    session.add(user)
    return user


def _create_in_tx(
    session: Session, *, name: str, business_name: str, phone: str, email: str | None,
    owner_name: str, owner_email: str, owner_password: str,
) -> tuple[Distributor, User]:
    if session.exec(select(Distributor.id).where(Distributor.phone == phone)).first():
        raise ConflictError("PHONE_TAKEN", "A distributor with this phone already exists")
    distributor = Distributor(name=name, business_name=business_name, phone=phone, email=email)
    session.add(distributor)
    session.flush()  # the audit row and user reference it
    owner = _new_user(session, distributor.id, name=owner_name, email=owner_email,
                      password=owner_password, role=UserRole.OWNER)
    session.add(NotificationSettings(distributor_id=distributor.id))  # the defaults, stored
    session.flush()
    record_audit_event(
        session, distributor.id, ActorType.SYSTEM, "distributor.created", "distributor", distributor.id,
        new_values=snapshot(distributor, ("name", "business_name", "phone", "email", "is_active")),
    )
    record_audit_event(
        session, distributor.id, ActorType.SYSTEM, "user.created", "user", owner.id,
        new_values=snapshot(owner, ("name", "email", "role")),
    )
    return distributor, owner


def create_distributor_with_owner(
    session: Session, *, name: str, business_name: str, phone: str, email: str | None,
    owner_name: str, owner_email: str, owner_password: str,
) -> tuple[Distributor, User]:
    with atomic(session):
        distributor, owner = _create_in_tx(
            session, name=name, business_name=business_name, phone=phone, email=email,
            owner_name=owner_name, owner_email=owner_email, owner_password=owner_password)
    session.refresh(distributor)
    session.refresh(owner)
    return distributor, owner


def create_user(
    session: Session, distributor_id: UUID, *, name: str, email: str, password: str, role: UserRole,
) -> User:
    with atomic(session):
        if not session.get(Distributor, distributor_id):
            raise NotFoundError("DISTRIBUTOR_NOT_FOUND", "Distributor not found")
        user = _new_user(session, distributor_id, name=name, email=email, password=password, role=role)
        session.flush()
        record_audit_event(
            session, distributor_id, ActorType.SYSTEM, "user.created", "user", user.id,
            new_values=snapshot(user, ("name", "email", "role")),
        )
    session.refresh(user)
    return user


# --- public registration ----------------------------------------------------------------

def register_distributor(session: Session, *, owner_name: str, business_name: str, email: str, phone: str,
                         password: str) -> tuple[Distributor, User]:
    """
    Sign-up: a new distributor, its OWNER and default settings, all or nothing.
    The e-mail must not be in use anywhere, because people sign in with it.
    """
    email = email.strip().lower()
    try:
        e164 = normalize_phone(phone)
    except InvalidPhoneNumber:
        raise InvalidInputError("INVALID_PHONE", "Enter a valid phone number") from None
    phone_taken = ConflictError("PHONE_TAKEN", "An account with this phone number already exists")
    try:
        with atomic(session):
            # E-mail is unique per distributor only in the schema, so two sign-ups take turns here.
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                            {"key": f"register:{email}"})
            if session.exec(select(User.id).where(func.lower(User.email) == email).limit(1)).first():
                raise ConflictError("EMAIL_TAKEN", "An account with this e-mail already exists. Sign in instead.")
            if session.exec(select(Distributor.id).where(Distributor.phone.in_(stored_forms(e164))).limit(1)).first():
                raise phone_taken
            distributor, owner = _create_in_tx(
                session, name=owner_name, business_name=business_name, phone=e164, email=email,
                owner_name=owner_name, owner_email=email, owner_password=password)
    except IntegrityError as exc:
        if "phone" in str(exc.orig):
            raise phone_taken from None
        raise
    session.refresh(distributor)
    session.refresh(owner)
    return distributor, owner


# --- setup wizard -----------------------------------------------------------------------

@dataclass(frozen=True)
class Progress:
    status: str
    step: str
    products: int
    stocked_products: int
    retailers: int
    whatsapp: str
    missing: list[str]


def progress(session: Session, distributor: Distributor) -> Progress:
    def count(query) -> int:
        return session.exec(query).one()

    d = distributor.id
    products = count(select(func.count()).select_from(Product).where(Product.distributor_id == d, Product.is_active))
    stocked = count(select(func.count()).select_from(Inventory).join(Product, Product.id == Inventory.product_id)
                    .where(Inventory.distributor_id == d, Product.is_active, Inventory.available_quantity > 0))
    retailers = count(select(func.count()).select_from(Retailer)
                      .where(Retailer.distributor_id == d, Retailer.is_active))
    missing = [name for name, n in (("PRODUCTS", products), ("INVENTORY", stocked), ("RETAILERS", retailers)) if not n]
    return Progress(distributor.onboarding_status, distributor.onboarding_step, products, stocked, retailers,
                    whatsapp_channel_service.view(session, d).status, missing)


def _locked(session: Session, distributor_id: UUID) -> Distributor:
    return session.exec(select(Distributor).where(Distributor.id == distributor_id)
                        .with_for_update(key_share=True).execution_options(populate_existing=True)).one()


def save_step(session: Session, distributor_id: UUID, step: OnboardingStep) -> Distributor:
    """Remember where to resume. Never reopens a completed setup."""
    with atomic(session):
        distributor = _locked(session, distributor_id)
        if distributor.onboarding_status != OnboardingStatus.COMPLETED.value:
            distributor.onboarding_status = OnboardingStatus.IN_PROGRESS.value
            distributor.onboarding_step, distributor.updated_at = step.value, utc_now()
            session.add(distributor)
    return distributor


def complete(session: Session, distributor_id: UUID, *, actor: Actor) -> Distributor:
    """WhatsApp is not required: connecting it can depend on an administrator."""
    with atomic(session):
        distributor = _locked(session, distributor_id)
        if distributor.onboarding_status == OnboardingStatus.COMPLETED.value:
            return distributor
        missing = progress(session, distributor).missing
        if missing:
            raise ConflictError("ONBOARDING_INCOMPLETE", "Add a product, its stock and a retailer first",
                                missing=missing)
        distributor.onboarding_status = OnboardingStatus.COMPLETED.value
        distributor.onboarding_step = OnboardingStep.REVIEW.value
        distributor.onboarding_completed_at = distributor.updated_at = utc_now()
        session.add(distributor)
        audit(session, actor, distributor.id, "distributor.onboarding_completed", "distributor", distributor.id)
    return distributor
