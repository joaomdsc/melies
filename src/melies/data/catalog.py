"""Typed loader and deterministic query engine for the Paris cinema knowledge base."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from difflib import get_close_matches
from functools import lru_cache
from pathlib import Path
from typing import Any

from melies.schemas.cinema import (
    CinemaRecord,
    ParisCinemaEvent,
    PassRule,
    PricingCatalog,
    ScreeningItem,
    TicketCostBreakdown,
)
from melies.schemas.common import ConcessionType, PassType
from melies.schemas.geography import ArrondissementRecord, Coordinates

_DATA_DIR = Path(__file__).resolve().parent
_FIXTURES_DIR = _DATA_DIR / "fixtures"

_ARRONDISSEMENT_NUM_RE = re.compile(r"\b(20|1[0-9]|[1-9])(?:\s*(?:er|e|eme|th|st|nd|rd))?\b")
_POSTAL_CODE_RE = re.compile(r"\b750(0[1-9]|1[0-9]|20)\b")


def normalize_text(value: str) -> str:
    """Fold accents, punctuation, and case for robust French/English matching."""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9\s]", " ", ascii_folded.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def haversine_meters(a: Coordinates, b: Coordinates) -> int:
    """Compute great-circle distance in integer meters between two WGS-84 points."""
    earth_radius_m = 6_371_000.0
    lat1 = math.radians(a.latitude)
    lat2 = math.radians(b.latitude)
    dlat = math.radians(b.latitude - a.latitude)
    dlon = math.radians(b.longitude - a.longitude)
    h = math.sin(dlat / 2.0) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2.0) ** 2
    return round(2.0 * earth_radius_m * math.asin(math.sqrt(h)))


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


class ParisCatalog:
    """In-memory typed repository over Paris cinemas, passes, arrondissements, and fixtures."""

    def __init__(self, data_dir: Path = _DATA_DIR) -> None:
        self._data_dir = data_dir
        self._fixtures_dir = data_dir / "fixtures"

        raw_cinemas: list[dict[str, Any]] = _load_json(data_dir / "paris_cinemas.json")
        self.cinemas: list[CinemaRecord] = [
            CinemaRecord.model_validate(item) for item in raw_cinemas
        ]
        self.cinemas_by_id: dict[str, CinemaRecord] = {c.cinema_id: c for c in self.cinemas}

        raw_pricing: dict[str, Any] = _load_json(data_dir / "passes_and_pricing.json")
        self.pricing: PricingCatalog = PricingCatalog.model_validate(raw_pricing)
        self.passes_by_type: dict[PassType, PassRule] = {
            p.pass_type: p for p in self.pricing.passes
        }

        raw_arrs: list[dict[str, Any]] = _load_json(data_dir / "paris_arrondissements.json")
        self.arrondissements: list[ArrondissementRecord] = [
            ArrondissementRecord.model_validate(item) for item in raw_arrs
        ]
        self.arrondissements_by_number: dict[int, ArrondissementRecord] = {
            a.number: a for a in self.arrondissements
        }

        raw_screenings: list[dict[str, Any]] = _load_json(self._fixtures_dir / "screenings.json")
        self.fixture_screenings: list[ScreeningItem] = [
            ScreeningItem.model_validate(item) for item in raw_screenings
        ]

        raw_events: list[dict[str, Any]] = _load_json(self._fixtures_dir / "festivals.json")
        self.fixture_events: list[ParisCinemaEvent] = [
            ParisCinemaEvent.model_validate(item) for item in raw_events
        ]

        self.fixture_tmdb: dict[str, Any] = _load_json(self._fixtures_dir / "tmdb_movies.json")
        self.fixture_routes: dict[str, dict[str, Any]] = _load_json(
            self._fixtures_dir / "routes.json"
        )

    def get_cinema(self, cinema_query: str) -> CinemaRecord | None:
        """Resolve a cinema by exact ID, normalized substring, or fuzzy name match."""
        q_norm = normalize_text(cinema_query)
        if not q_norm:
            return None

        slug_candidate = q_norm.replace(" ", "-")
        if slug_candidate in self.cinemas_by_id:
            return self.cinemas_by_id[slug_candidate]

        if cinema_query in self.cinemas_by_id:
            return self.cinemas_by_id[cinema_query]

        # Exact or substring match against normalized cinema names
        for cinema in self.cinemas:
            c_norm = normalize_text(cinema.name)
            if q_norm == c_norm or q_norm in c_norm or c_norm in q_norm:
                return cinema

        # Fuzzy fallback
        name_map = {normalize_text(c.name): c for c in self.cinemas}
        matches = get_close_matches(q_norm, list(name_map.keys()), n=1, cutoff=0.6)
        if matches:
            return name_map[matches[0]]
        return None

    def suggest_similar_cinemas(self, cinema_query: str, limit: int = 3) -> list[str]:
        """Return closest cinema names for actionable `ToolError.recovery_instruction` hints."""
        q_norm = normalize_text(cinema_query)
        if not q_norm:
            return [c.name for c in self.cinemas[:limit]]

        suggestions: list[str] = []
        seen: set[str] = set()

        # 1. Substring or token matches first (handles short queries like "Champo")
        q_tokens = set(q_norm.split())
        for cinema in self.cinemas:
            c_norm = normalize_text(cinema.name)
            if q_norm in c_norm or (q_tokens and q_tokens & set(c_norm.split())):
                if cinema.name not in seen:
                    suggestions.append(cinema.name)
                    seen.add(cinema.name)
                if len(suggestions) >= limit:
                    return suggestions

        # 2. Fuzzy fallback across full and short display names
        alias_map: dict[str, str] = {}
        for cinema in self.cinemas:
            alias_map[normalize_text(cinema.name)] = cinema.name
            short = cinema.name.split("\u2013")[0].split("(")[0].strip()
            alias_map[normalize_text(short)] = cinema.name

        for match in get_close_matches(q_norm, list(alias_map.keys()), n=limit * 2, cutoff=0.35):
            name = alias_map[match]
            if name not in seen:
                suggestions.append(name)
                seen.add(name)
            if len(suggestions) >= limit:
                break
        return suggestions

    def resolve_area(
        self, area_query: str
    ) -> tuple[ArrondissementRecord | None, Coordinates | None]:
        """Resolve an arrondissement number, postal code, neighborhood, or metro hub in Paris."""
        q_norm = normalize_text(area_query)
        if not q_norm:
            return None, None

        # 1. Postal code (75001..75020)
        postal_match = _POSTAL_CODE_RE.search(q_norm)
        if postal_match:
            arr_num = int(postal_match.group(1))
            arr = self.arrondissements_by_number.get(arr_num)
            if arr:
                return arr, arr.center

        # 2. Neighborhood or major metro hub match
        for arr in self.arrondissements:
            for neighborhood in arr.neighborhoods:
                if normalize_text(neighborhood) in q_norm or q_norm in normalize_text(neighborhood):
                    return arr, arr.center
            for hub in arr.major_hubs:
                hub_norm = normalize_text(hub)
                if hub_norm in q_norm or (len(q_norm) >= 4 and q_norm in hub_norm):
                    return arr, arr.center

        # 3. Direct arrondissement number (e.g., "5e", "11", "12eme arrondissement")
        num_match = _ARRONDISSEMENT_NUM_RE.search(q_norm)
        if num_match:
            arr_num = int(num_match.group(1))
            arr = self.arrondissements_by_number.get(arr_num)
            if arr:
                return arr, arr.center

        # 4. Specific cinema name as area anchor
        cinema = self.get_cinema(area_query)
        if cinema:
            arr = self.arrondissements_by_number[cinema.arrondissement]
            return arr, Coordinates(latitude=cinema.latitude, longitude=cinema.longitude)

        return None, None

    def calculate_ticket_cost(
        self,
        cinema: CinemaRecord,
        *,
        user_passes: list[PassType] | None = None,
        party_size: int = 1,
        is_morning: bool = False,
        format_tag: str = "standard",
        concession_type: ConcessionType = ConcessionType.NONE,
    ) -> TicketCostBreakdown:
        """Compute optimal ticket cost considering user passes, concessions, and surcharges."""
        return calculate_ticket_cost(
            cinema,
            self.pricing,
            user_passes=user_passes,
            party_size=party_size,
            is_morning=is_morning,
            format_tag=format_tag,
            concession_type=concession_type,
        )


def calculate_ticket_cost(
    cinema: CinemaRecord,
    pricing: PricingCatalog,
    *,
    user_passes: list[PassType] | None = None,
    party_size: int = 1,
    is_morning: bool = False,
    format_tag: str = "standard",
    concession_type: ConcessionType = ConcessionType.NONE,
) -> TicketCostBreakdown:
    """Pure deterministic pricing engine for a Parisian cinema screening."""
    passes_by_type = {p.pass_type: p for p in pricing.passes}
    base_surcharge = pricing.format_surcharges_eur.get(format_tag, 0.0)
    standard_ref_unit = cinema.standard_price_eur + base_surcharge
    standard_ref_total = round(standard_ref_unit * party_size, 2)

    notes: list[str] = []
    # Check eligible user passes and select the lowest effective out-of-pocket cost
    eligible_passes = [p for p in (user_passes or []) if p in cinema.accepted_passes]
    best_pass: PassType | None = None
    best_pass_unit: float | None = None
    best_pass_surcharge: float = 0.0

    for pass_type in eligible_passes:
        rule = passes_by_type[pass_type]
        pass_surcharge = rule.format_surcharges_eur.get(format_tag, base_surcharge)
        candidate_unit = rule.per_screening_effective_eur + pass_surcharge
        if best_pass_unit is None or candidate_unit < best_pass_unit:
            best_pass = pass_type
            best_pass_unit = candidate_unit
            best_pass_surcharge = pass_surcharge

    # Determine best non-pass cash unit price (morning vs concession vs standard)
    cash_base = cinema.standard_price_eur
    cash_label = "standard rate"
    if is_morning and cinema.morning_price_eur < cash_base:
        cash_base = cinema.morning_price_eur
        cash_label = "morning (matinée) rate"
    if concession_type != ConcessionType.NONE and cinema.concession_price_eur < cash_base:
        cash_base = cinema.concession_price_eur
        cash_label = f"{concession_type.value} concession rate"
    cash_unit_total = cash_base + base_surcharge

    if best_pass is not None and best_pass_unit is not None and best_pass_unit <= cash_unit_total:
        rule = passes_by_type[best_pass]
        # Monthly unlimited passes cover 1 holder (additional guests pay cash rate);
        # Carte CIP prepaid packs can cover the entire party.
        if rule.billing_model == "prepaid_pack":
            total_eur = round(best_pass_unit * party_size, 2)
            unit_price = rule.per_screening_effective_eur
            notes.append(
                f"{rule.display_name} accepted for all {party_size} ticket(s) "
                f"(~{unit_price:.2f} EUR effective per entry)."
            )
        else:
            guest_count = max(0, party_size - 1)
            total_eur = round(best_pass_unit + (guest_count * cash_unit_total), 2)
            unit_price = rule.per_screening_effective_eur
            notes.append(f"{rule.display_name} covers 1 seat (0.00 EUR base ticket).")
            if guest_count > 0:
                notes.append(
                    f"{guest_count} companion ticket(s) priced at {cash_label} "
                    f"({cash_unit_total:.2f} EUR each)."
                )
        if best_pass_surcharge > 0:
            notes.append(f"Format supplement for {format_tag}: +{best_pass_surcharge:.2f} EUR.")
        savings = round(max(0.0, standard_ref_total - total_eur), 2)
        return TicketCostBreakdown(
            cinema_id=cinema.cinema_id,
            cinema_name=cinema.name,
            party_size=party_size,
            recommended_pass_used=best_pass,
            unit_price_eur=round(unit_price, 2),
            surcharge_eur=round(best_pass_surcharge, 2),
            total_price_eur=total_eur,
            standard_reference_total_eur=standard_ref_total,
            savings_vs_standard_eur=savings,
            pricing_notes=notes,
        )

    total_eur = round(cash_unit_total * party_size, 2)
    notes.append(f"Applied {cash_label}: {cash_base:.2f} EUR per ticket.")
    if base_surcharge > 0:
        notes.append(f"Format supplement for {format_tag}: +{base_surcharge:.2f} EUR.")
    if user_passes and not eligible_passes:
        accepted_names = ", ".join(p.value for p in cinema.accepted_passes) or "none"
        notes.append(
            f"None of your saved passes are accepted here (cinema accepts: {accepted_names})."
        )
    savings = round(max(0.0, standard_ref_total - total_eur), 2)
    return TicketCostBreakdown(
        cinema_id=cinema.cinema_id,
        cinema_name=cinema.name,
        party_size=party_size,
        recommended_pass_used=None,
        unit_price_eur=round(cash_base, 2),
        surcharge_eur=round(base_surcharge, 2),
        total_price_eur=total_eur,
        standard_reference_total_eur=standard_ref_total,
        savings_vs_standard_eur=savings,
        pricing_notes=notes,
    )


@lru_cache(maxsize=1)
def get_catalog() -> ParisCatalog:
    """Return a cached singleton `ParisCatalog` loaded from package data."""
    return ParisCatalog()
