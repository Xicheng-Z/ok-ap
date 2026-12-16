"""A warehouse row shared by the legacy reader and page-only reader."""

from dataclasses import dataclass


@dataclass(frozen=True)
class WarehouseCard:
    x: int
    icon: str | None
    tier: int | None
    quantity: int | None
