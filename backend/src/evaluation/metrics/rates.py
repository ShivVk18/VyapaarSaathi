"""Counted rates that keep their numerator and denominator."""

from dataclasses import dataclass


@dataclass
class Rate:
    hits: int = 0
    total: int = 0

    def add(self, ok: bool) -> None:
        self.total += 1
        self.hits += int(bool(ok))

    @property
    def value(self) -> float | None:
        return self.hits / self.total if self.total else None

    def as_dict(self) -> dict:
        return {"value": None if self.value is None else round(self.value, 4), "hits": self.hits, "total": self.total}


def pct(value: float | None) -> float | None:
    return None if value is None else round(100 * value, 1)
