"""
Operator-side onboarding: create a distributor with its first OWNER, or add
a user to an existing distributor. Not exposed over HTTP (there is no public
registration); used by the CLI in src/cli.py.
"""

from uuid import UUID

from sqlalchemy import func
from sqlmodel import Session, select

from src.core.database import atomic
from src.core.passwords import hash_password, password_problems
from src.models.audit_log import ActorType
from src.models.distributor import Distributor
from src.models.user import User, UserRole
from src.services.audit_service import record_audit_event, snapshot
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


def create_distributor_with_owner(
    session: Session, *, name: str, business_name: str, phone: str, email: str | None,
    owner_name: str, owner_email: str, owner_password: str,
) -> tuple[Distributor, User]:
    with atomic(session):
        if session.exec(select(Distributor.id).where(Distributor.phone == phone)).first():
            raise ConflictError("PHONE_TAKEN", "A distributor with this phone already exists")
        distributor = Distributor(name=name, business_name=business_name, phone=phone, email=email)
        session.add(distributor)
        session.flush()  # the audit row and user reference it
        owner = _new_user(session, distributor.id, name=owner_name, email=owner_email,
                          password=owner_password, role=UserRole.OWNER)
        session.flush()
        record_audit_event(
            session, distributor.id, ActorType.SYSTEM, "distributor.created", "distributor", distributor.id,
            new_values=snapshot(distributor, ("name", "business_name", "phone", "email", "is_active")),
        )
        record_audit_event(
            session, distributor.id, ActorType.SYSTEM, "user.created", "user", owner.id,
            new_values=snapshot(owner, ("name", "email", "role")),
        )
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
