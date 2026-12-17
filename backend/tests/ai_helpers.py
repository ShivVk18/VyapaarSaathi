"""Shared helpers for the AI order-processing tests."""

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

from src.services.ai.base import ChatMessage, LLMError, StructuredLLM


API = "/api/v1"
CONV = f"{API}/conversations/"
AI = f"{API}/ai"

# name, sku, unit, base price, stock (None = no inventory row), category, brand
CATALOG = [
    ("Maggi Masala Noodles 70g", "MAG-70", "packet", "14.00", "200", "Noodles", "Nestle"),
    ("Maggi Masala Noodles Carton", "MAG-CTN", "carton", "1250.00", "12", "Noodles", "Nestle"),
    ("Parle-G 100g", "PG-100", "packet", "10.00", "500", "Biscuits", "Parle"),
    ("Parle-G 250g", "PG-250", "packet", "25.00", "300", "Biscuits", "Parle"),
    ("Parle-G Family Pack", "PG-FAM", "packet", "50.00", None, "Biscuits", "Parle"),
    ("Fortune Soyabean Oil 15L Tin", "FOR-SOY-15", "tin", "2100.00", "30", "Edible Oil", "Fortune"),
    ("Fortune Soyabean Oil 1L", "FOR-SOY-1", "bottle", "150.00", "100", "Edible Oil", "Fortune"),
    ("Tata Salt 1kg", "TATA-SALT-1", "packet", "28.00", "100", "Staples", "Tata"),
]


def code(response) -> str:
    return response.json()["detail"]["code"]


def build_catalog(client: TestClient, headers: dict, *, credit_limit: str = "100000") -> SimpleNamespace:
    categories: dict[str, str] = {}
    products: dict[str, dict] = {}
    for name, sku, unit, price, stock, category, brand in CATALOG:
        if category not in categories:
            r = client.post(f"{API}/categories/", json={"name": category}, headers=headers)
            assert r.status_code == 201, r.text
            categories[category] = r.json()["id"]
        r = client.post(f"{API}/products/", json={
            "category_id": categories[category], "name": name, "sku": sku, "unit": unit,
            "base_price": price, "brand": brand,
        }, headers=headers)
        assert r.status_code == 201, r.text
        products[sku] = r.json()
        if stock is not None:
            r = client.post(f"{API}/inventory/", json={"product_id": products[sku]["id"], "available_quantity": stock},
                            headers=headers)
            assert r.status_code == 201, r.text
    retailer = client.post(f"{API}/retailers/", json={
        "name": "Gupta Kirana", "phone": "9811111111", "credit_limit": credit_limit}, headers=headers).json()
    conversation = client.post(CONV, json={"retailer_id": retailer["id"]}, headers=headers).json()
    return SimpleNamespace(products=products, retailer=retailer, conversation=conversation, categories=categories)


def inbound(client: TestClient, headers: dict, conversation_id: str, text: str) -> dict:
    r = client.post(f"{CONV}{conversation_id}/messages", json={
        "direction": "INBOUND", "sender_type": "RETAILER", "content": text}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def process(client: TestClient, headers: dict, message_id: str):
    return client.post(f"{AI}/process-message", json={"message_id": message_id}, headers=headers)


def say(client: TestClient, headers: dict, conversation_id: str, text: str) -> dict:
    """Store an inbound message and process it; returns the response body."""
    message = inbound(client, headers, conversation_id, text)
    r = process(client, headers, message["id"])
    assert r.status_code == 200, r.text
    return r.json()


class FakeProvider:
    """
    Scripted LLM provider. `responses` maps a task keyword found in the
    system prompt ("classify" / "extract") to either a dict (returned as
    JSON), a string (returned raw) or an exception instance (raised).
    """

    name = "fake"
    model = "fake-1"

    def __init__(self, responses: dict[str, Any] | Callable[[list[ChatMessage]], Any],
                 on_call: Callable[[], None] | None = None) -> None:
        self.responses = responses
        self.calls: list[list[ChatMessage]] = []
        self.on_call = on_call

    def supported_modes(self):
        return ("json_schema", "json_object", "prompt")

    def complete(self, messages, *, mode, schema, schema_name, timeout, temperature):
        self.calls.append(messages)
        if self.on_call:
            self.on_call()
        if callable(self.responses):
            out = self.responses(messages)
        else:
            task = "intent" if schema_name == "LLMIntentOutput" else "extract"
            out = self.responses[task]
            if isinstance(out, list):  # successive answers
                out = out.pop(0) if len(out) > 1 else out[0]
        if isinstance(out, (LLMError, Exception)):
            raise out
        return out if isinstance(out, str) else json.dumps(out)


def fake_llm(responses, **kwargs) -> StructuredLLM:
    on_call = kwargs.pop("on_call", None)
    return StructuredLLM(FakeProvider(responses, on_call=on_call), sleep=lambda _: None, **kwargs)


def intent_json(intent: str, confidence: float = 0.9, **extra) -> dict:
    return {"intent": intent, "secondary_intents": [], "confidence": confidence, "requires_human": False,
            "needs_clarification": False, "product_mentions": [], "instruction_detected": False,
            "reasoning_summary": "test", **extra}


def extraction_json(items: list[dict] | None = None, **extra) -> dict:
    full_items = [{"product_mention": None, "quantity": None, "unit_mention": None, "size_mention": None,
                   "operation": "ADD", "from_quantity": None, **i} for i in (items or [])]
    return {"items": full_items, "uses_previous_rate": False, "repeat_last_order": False, "repeat_day_hint": None,
            "delivery_date_mention": None, "confirmation": None, "notes": None, **extra}
