"""
Shared fixtures.

Tests run against an isolated database, never the development one:
TEST_DATABASE_URL (default: database "vyapaar_test" on the docker-compose
server). Its name must end in "_test". It is created if missing and
migrated to head with Alembic at the start of the run. Each test runs
inside an outer transaction that is rolled back.

A random JWT secret is generated per run. Requests authenticate with real
access tokens. The X-Distributor-ID / X-User-ID entries in the header
fixtures are test metadata only: the server ignores them (see
test_auth.py::test_spoofed_tenant_headers_are_ignored).

    .venv/bin/python -m pytest tests -q
"""

import os
import secrets
from pathlib import Path

from sqlalchemy.engine import make_url

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://vyapaar_user:local_dev_password@localhost:5433/vyapaar_test",
)
if not (make_url(TEST_DATABASE_URL).database or "").endswith("_test"):
    raise RuntimeError("Refusing to run tests: TEST_DATABASE_URL must name a *_test database")

# Must happen before anything imports src.core.config.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(48)
# Never let a developer's .env point the tests at the real Kipps workspace.
os.environ["MESSAGING_PROVIDER"] = "none"
os.environ["CRM_PROVIDER"] = "none"
os.environ["KIPPS_API_KEY"] = ""
os.environ["KIPPS_POLL_DISTRIBUTOR_ID"] = ""
os.environ["KIPPS_WHATSAPP_AGENT_UUID"] = ""
for _kind in ("QUOTATION", "FOLLOWUP", "ORDER_CONFIRMED", "PAYMENT_REMINDER", "CHOOSE_DISTRIBUTOR"):
    for _suffix in ("", "_EN", "_HI", "_HINGLISH"):
        os.environ[f"KIPPS_{_kind}_TEMPLATE{_suffix}"] = ""
os.environ["AUTOMATION_MODE"] = "backend"


def _prepare_test_database() -> None:
    import psycopg
    from alembic import command
    from alembic.config import Config

    url = make_url(TEST_DATABASE_URL)
    admin = url.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False)
    with psycopg.connect(admin, autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (url.database,)).fetchone():
            conn.execute(f'CREATE DATABASE "{url.database}"')

    backend = Path(__file__).resolve().parent.parent
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    command.upgrade(config, "head")  # alembic/env.py reads DATABASE_URL


_prepare_test_database()

from collections.abc import Generator  # noqa: E402
from contextlib import nullcontext  # noqa: E402
from decimal import Decimal  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from uuid import UUID, uuid4  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlmodel import Session  # noqa: E402

from src.core.database import engine, get_session, get_session_factory  # noqa: E402
from src.main import app  # noqa: E402
from src.models.distributor import Distributor  # noqa: E402
from src.models.user import User, UserRole  # noqa: E402
from src.services.auth_service import start_session  # noqa: E402
from src.webhooks.rate_limit import limiter  # noqa: E402


@pytest.fixture()
def session() -> Generator[Session, None, None]:
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture(autouse=True)
def _fresh_rate_limits() -> None:
    limiter.reset()


@pytest.fixture()
def client(session: Session) -> Generator[TestClient, None, None]:
    app.dependency_overrides[get_session] = lambda: session
    # Background tasks (webhook processing) reuse the rolled-back test session.
    app.dependency_overrides[get_session_factory] = lambda: (lambda: nullcontext(session))
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def make_distributor(session: Session) -> Distributor:
    distributor = Distributor(
        name="Test Distributor",
        business_name="Test Traders",
        phone=f"+91{uuid4().int % 10**10:010d}",
    )
    session.add(distributor)
    session.commit()
    session.refresh(distributor)
    return distributor


def auth_headers(session: Session, user: User) -> dict[str, str]:
    """Bearer token for `user` (a real session), plus test metadata keys."""
    tokens = start_session(session, user, device_info="pytest")
    return {
        "Authorization": f"Bearer {tokens.access_token}",
        "X-Distributor-ID": str(user.distributor_id),
        "X-User-ID": str(user.id),
    }


def tenant_headers(session: Session) -> dict[str, str]:
    """A new distributor with an OWNER, authenticated as that owner."""
    distributor = make_distributor(session)
    return auth_headers(session, make_user(session, str(distributor.id), UserRole.OWNER))


@pytest.fixture()
def headers(session: Session) -> dict[str, str]:
    """OWNER of a fresh distributor."""
    return tenant_headers(session)


@pytest.fixture()
def other_headers(session: Session) -> dict[str, str]:
    """OWNER of a second, unrelated distributor."""
    return tenant_headers(session)


# --- API helpers for building related records -------------------------------

def make_product(
    client: TestClient,
    headers: dict,
    sku: str = "COLA-750",
    base_price: str = "38.50",
) -> dict:
    category = client.post(
        "/api/v1/categories/", json={"name": f"Category {sku}"}, headers=headers
    )
    assert category.status_code == 201, category.text
    product = client.post(
        "/api/v1/products/",
        json={
            "category_id": category.json()["id"],
            "name": f"Product {sku}",
            "sku": sku,
            "unit": "bottle",
            "base_price": base_price,
        },
        headers=headers,
    )
    assert product.status_code == 201, product.text
    return product.json()


def make_retailer(client: TestClient, headers: dict, phone: str = "9876543210") -> dict:
    retailer = client.post(
        "/api/v1/retailers/",
        json={"name": f"Store {phone}", "phone": phone},
        headers=headers,
    )
    assert retailer.status_code == 201, retailer.text
    return retailer.json()


# --- users and order fixtures -----------------------------------------------

def make_user(session: Session, distributor_id: str, role: "UserRole") -> User:
    user = User(
        distributor_id=UUID(distributor_id),
        name=f"{role.value.title()} User",
        email=f"{uuid4().hex[:12]}@example.com",
        password_hash="not-used-in-dev",
        role=role,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@pytest.fixture()
def owner_headers(headers: dict) -> dict[str, str]:
    return headers


@pytest.fixture()
def staff_headers(session: Session, headers: dict) -> dict[str, str]:
    """A STAFF user of the same distributor as `headers`."""
    return auth_headers(session, make_user(session, headers["X-Distributor-ID"], UserRole.STAFF))


def make_stocked_product(
    client: TestClient,
    headers: dict,
    sku: str,
    base_price: str,
    stock: str,
) -> dict:
    product = make_product(client, headers, sku=sku, base_price=base_price)
    if Decimal(stock) > 0:
        response = client.post(
            "/api/v1/inventory/",
            json={"product_id": product["id"], "available_quantity": stock},
            headers=headers,
        )
        assert response.status_code == 201, response.text
    return product


@pytest.fixture()
def world(client: TestClient, headers: dict) -> SimpleNamespace:
    """
    A retailer with credit_limit 10,000 and two stocked products:
      cola:  base 40.00, retailer-specific price 35.00, stock 100
      chips: base 20.00, no special price,               stock 50
    """
    retailer = client.post(
        "/api/v1/retailers/",
        json={"name": "Sharma Kirana", "phone": "9876543210", "credit_limit": "10000"},
        headers=headers,
    ).json()
    cola = make_stocked_product(client, headers, "COLA", "40.00", "100")
    chips = make_stocked_product(client, headers, "CHIPS", "20.00", "50")
    response = client.post(
        "/api/v1/retailer-pricing/",
        json={"retailer_id": retailer["id"], "product_id": cola["id"], "price": "35.00"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return SimpleNamespace(retailer=retailer, cola=cola, chips=chips)


def stock_of(client: TestClient, headers: dict, product_id: str) -> tuple[str, str]:
    """(available_quantity, reserved_quantity) for a product."""
    body = client.get(f"/api/v1/inventory/product/{product_id}", headers=headers).json()
    return body["available_quantity"], body["reserved_quantity"]


def balance_of(client: TestClient, headers: dict, retailer_id: str) -> str:
    return client.get(
        f"/api/v1/credit-ledger/retailer/{retailer_id}/balance", headers=headers
    ).json()["outstanding_balance"]
