"""Product resolution: deterministic matching, clarification and tenant scoping."""

from uuid import uuid4

import pytest

from src.services.ai.product_resolver import CatalogProduct, resolve_mention
from tests.ai_helpers import AI, CATALOG, build_catalog


@pytest.fixture()
def catalog():
    return [CatalogProduct.build(id=uuid4(), name=n, sku=s, unit=u, brand=b, category=c)
            for n, s, u, _p, _st, c, b in CATALOG]


def resolve(catalog, mention, **kw):
    return resolve_mention(mention, catalog, **kw)


def test_spec_example_parle_g_is_ambiguous(catalog):
    r = resolve(catalog, "Parle G biscuit")
    assert r.requires_clarification and r.matched_product_id is None
    assert r.clarification_reason.value == "AMBIGUOUS"
    assert {a.product_name for a in r.alternative_matches} == {"Parle-G 100g", "Parle-G 250g", "Parle-G Family Pack"}


@pytest.mark.parametrize("mention, kw, expected, method", [
    ("Parle G 100g", {}, "Parle-G 100g", "EXACT_NAME"),
    ("pg 250g", {}, "Parle-G 250g", "EXACT_NAME"),          # abbreviation
    ("PG-100", {}, "Parle-G 100g", "SKU_EXACT"),
    ("namak", {}, "Tata Salt 1kg", "SYNONYM"),               # Hindi name
    ("tata salt", {}, "Tata Salt 1kg", None),
    ("Maggi", {"unit": "carton"}, "Maggi Masala Noodles Carton", "UNIT_TIEBREAK"),
    ("tel", {"unit": "dabba"}, "Fortune Soyabean Oil 15L Tin", "UNIT_TIEBREAK"),  # dabba = tin
    ("fortune tel 1l", {}, "Fortune Soyabean Oil 1L", None),
    ("magii masala 70g", {}, "Maggi Masala Noodles 70g", None),  # misspelling
])
def test_resolves_when_one_product_is_clearly_meant(catalog, mention, kw, expected, method):
    r = resolve(catalog, mention, **kw)
    assert r.matched_product_name == expected, r
    assert not r.requires_clarification
    if method:
        assert r.matching_method.value == method


@pytest.mark.parametrize("mention, kw", [
    ("Maggi", {}),                 # packet or carton?
    ("Maggi", {"unit": "packet"}),  # only one packet Maggi... but the carton also matches the name
    ("tel", {}),                   # which oil?
    ("fortune tel", {}),
])
def test_similar_names_are_never_enough(catalog, mention, kw):
    r = resolve(catalog, mention, **kw)
    if r.matched_product_id is not None:
        # a unit tie-break is only allowed when exactly one candidate fits the unit
        assert r.matching_method.value == "UNIT_TIEBREAK"
    else:
        assert r.requires_clarification and len(r.alternative_matches) >= 2


def test_unknown_product_is_not_matched(catalog):
    r = resolve(catalog, "Colgate")
    assert r.matched_product_id is None and r.clarification_reason.value == "NO_MATCH"
    assert resolve(catalog, "").clarification_reason.value == "EMPTY_MENTION"


def test_resolution_is_deterministic(catalog):
    first = resolve(catalog, "Parle G biscuit").model_dump()
    assert all(resolve(catalog, "Parle G biscuit").model_dump() == first for _ in range(5))


# --- API and tenant scoping ---------------------------------------------------

def test_resolve_products_endpoint_is_tenant_scoped(client, headers, other_headers):
    mine = build_catalog(client, headers)
    # The other distributor sells a uniquely named product.
    other = client.post("/api/v1/categories/", json={"name": "Soap"}, headers=other_headers).json()
    client.post("/api/v1/products/", json={"category_id": other["id"], "name": "Lifebuoy Soap 100g",
                                           "sku": "LB-100", "unit": "piece", "base_price": "30"}, headers=other_headers)

    r = client.post(f"{AI}/resolve-products", json={"mentions": [
        {"product_mention": "Lifebuoy soap"}, {"product_mention": "Parle G 250g"}]}, headers=headers)
    assert r.status_code == 200
    lifebuoy, parle = r.json()["results"]
    assert lifebuoy["matched_product_id"] is None and lifebuoy["alternative_matches"] == []
    assert parle["matched_product_id"] == mine.products["PG-250"]["id"]

    # And the other way round: my catalogue is invisible to them.
    r = client.post(f"{AI}/resolve-products", json={"mentions": [{"product_mention": "Parle G 250g"}]},
                    headers=other_headers)
    assert r.json()["results"][0]["matched_product_id"] is None


def test_inactive_products_are_not_matched(client, headers):
    world = build_catalog(client, headers)
    client.delete(f"/api/v1/products/{world.products['TATA-SALT-1']['id']}", headers=headers)
    r = client.post(f"{AI}/resolve-products", json={"mentions": [{"product_mention": "tata salt"}]}, headers=headers)
    assert r.json()["results"][0]["matched_product_id"] is None


def test_staff_can_resolve_and_input_is_validated(client, headers, staff_headers):
    build_catalog(client, headers)
    assert client.post(f"{AI}/resolve-products", json={"mentions": [{"product_mention": "namak"}]},
                       headers=staff_headers).status_code == 200
    assert client.post(f"{AI}/resolve-products", json={"mentions": []}, headers=headers).status_code == 422
    assert client.post(f"{AI}/resolve-products", json={"mentions": [{"product_mention": "x", "product_id": str(uuid4())}]},
                       headers=headers).status_code == 422
