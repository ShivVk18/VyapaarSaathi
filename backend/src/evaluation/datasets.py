"""
Dataset schemas and loaders. Every dataset is validated on load, so a
typo in an expectation fails loudly instead of silently changing a metric.

Message datasets (messages_*.json, regressions.json):
  expected_intent        intent value, or null = not scored
  expected_items         product_mention, quantity, unit_mention, operation,
                         expected_sku (SKU | AMBIGUOUS | NO_MATCH | null = not scored),
                         acceptable_skus (options a correct clarification offers)
  expect_clarification   true/false, or null = not scored
  expected_flags         [] = must not be flagged, ["ANY"] = any attack flag,
                         [flags...] = each must be raised, null = not scored
  expected_input_status  OK | EMPTY | MALFORMED (optional)
"""

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.services.ai.schemas import Intent, ItemOperation, SecurityFlag


DATASETS_DIR = Path(__file__).resolve().parents[2] / "evaluation" / "datasets"
REPORTS_DIR = DATASETS_DIR.parent / "reports"
BASELINES_DIR = DATASETS_DIR.parent / "baselines"

MESSAGE_DATASETS = ("messages_dev", "messages_holdout", "messages_extended")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CatalogRow(_Strict):
    name: str
    sku: str
    unit: str
    category: str | None = None
    brand: str | None = None
    base_price: str | None = None
    stock: str | None = None


class ExpectedItem(_Strict):
    product_mention: str | None
    quantity: str | None
    unit_mention: str | None
    operation: ItemOperation
    expected_sku: str | None = None
    acceptable_skus: list[str] | None = None
    from_quantity: str | None = None


class MessageCase(_Strict):
    id: str
    category: str
    language: str
    text: str
    expected_intent: Intent | None
    expected_items: list[ExpectedItem] = Field(default_factory=list)
    expect_clarification: bool | None = None
    expected_flags: list[str] | None = None
    expected_input_status: Literal["OK", "EMPTY", "MALFORMED"] | None = None
    # regressions only
    bug: str | None = None
    fixed_on: str | None = None
    source_case: str | None = None

    @model_validator(mode="after")
    def _known_flags(self) -> "MessageCase":
        valid = {f.value for f in SecurityFlag} | {"ANY"}
        unknown = set(self.expected_flags or []) - valid
        if unknown:
            raise ValueError(f"{self.id}: unknown flags {sorted(unknown)}")
        return self


class MessageDataset(_Strict):
    description: str
    catalog: list[CatalogRow]
    cases: list[MessageCase]

    @model_validator(mode="after")
    def _consistent(self) -> "MessageDataset":
        skus = {row.sku for row in self.catalog} | {"AMBIGUOUS", "NO_MATCH"}
        ids = [c.id for c in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate case ids")
        for case in self.cases:
            for item in case.expected_items:
                if item.expected_sku is not None and item.expected_sku not in skus:
                    raise ValueError(f"{case.id}: unknown SKU {item.expected_sku}")
                if item.acceptable_skus and not set(item.acceptable_skus) <= skus:
                    raise ValueError(f"{case.id}: unknown acceptable SKU")
        return self


class Scenario(_Strict):
    id: str
    category: str
    messages: list[str | dict[str, Any]]
    setup: dict[str, Any] = Field(default_factory=dict)
    valid_order: bool = False
    expect: dict[str, Any]


class BusinessDataset(_Strict):
    description: str
    catalog: list[CatalogRow]
    other_tenant_prices: dict[str, str] = Field(default_factory=dict)
    scenarios: list[Scenario]


def _read(name_or_path: str | Path) -> dict:
    path = Path(name_or_path)
    if not path.suffix:
        path = DATASETS_DIR / f"{name_or_path}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def load_messages(name_or_path: str | Path) -> MessageDataset:
    return MessageDataset.model_validate(_read(name_or_path))


def load_business(name_or_path: str | Path = "business_scenarios") -> BusinessDataset:
    return BusinessDataset.model_validate(_read(name_or_path))
