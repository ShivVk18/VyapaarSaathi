from collections.abc import Generator, Iterator
from contextlib import contextmanager

from sqlmodel import Session, create_engine

from src.core.config import settings


engine = create_engine(
    settings.DATABASE_URL,
    echo=True,
    pool_pre_ping=True,
)


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session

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
