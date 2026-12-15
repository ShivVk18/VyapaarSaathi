from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session


def commit_or_409(session: Session, conflicts: dict[str, str]) -> None:
    """
    Commit the session. If a unique constraint named in `conflicts` is
    violated, roll back and raise 409 with the mapped message. Any other
    integrity error is rolled back and re-raised.
    """
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        for constraint_name, detail in conflicts.items():
            if constraint_name in str(exc.orig):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=detail,
                ) from exc
        raise
