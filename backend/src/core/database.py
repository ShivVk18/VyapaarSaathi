from collections.abc import Callable, Generator, Iterator
from contextlib import AbstractContextManager, contextmanager

from sqlmodel import Session, create_engine

from src.core.config import settings


engine = create_engine(
    settings.DATABASE_URL,
    echo=settings.DB_ECHO,
    pool_pre_ping=True,
)


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session


@contextmanager
def session_scope() -> Iterator[Session]:
    """A fresh session for work outside a request, e.g. background tasks."""
    with Session(engine) as session:
        yield session


def get_session_factory() -> Callable[[], AbstractContextManager[Session]]:
    """
    Dependency for code that must open its own session after the request
    ends (background tasks). Tests override it to reuse their session.
    """
    return session_scope


@contextmanager
def atomic(session: Session) -> Iterator[None]:
    """
    Run a block as one transaction: commit if it completes, roll back
    everything if it raises. Row locks taken inside are held until then.
    """
    try:
        yield
        session.commit()
    except BaseException:
        session.rollback()
        raise
