"""Curated Paris cinema catalog and deterministic offline fixture loaders."""

from melies.data.catalog import (
    ParisCatalog,
    calculate_ticket_cost,
    get_catalog,
    haversine_meters,
    normalize_text,
)

__all__ = [
    "ParisCatalog",
    "calculate_ticket_cost",
    "get_catalog",
    "haversine_meters",
    "normalize_text",
]
