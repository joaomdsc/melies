"""Unit tests for the Paris cinema knowledge base, arrondissement resolver, and pricing engine."""

from __future__ import annotations

from melies.data.catalog import ParisCatalog, haversine_meters
from melies.schemas.common import ConcessionType, PassType
from melies.schemas.geography import Coordinates


def test_paris_catalog_loads_complete_cinemas_arrondissements_and_fixtures() -> None:
    catalog = ParisCatalog()

    assert len(catalog.cinemas) >= 40
    assert len({c.cinema_id for c in catalog.cinemas}) == len(catalog.cinemas)
    assert len(catalog.arrondissements) == 20
    assert set(catalog.arrondissements_by_number.keys()) == set(range(1, 21))
    assert len(catalog.fixture_screenings) >= 12
    assert len(catalog.fixture_events) >= 5
    assert "nouvelle vague" in catalog.fixture_tmdb["movements"]


def test_cinema_lookup_and_area_resolution() -> None:
    catalog = ParisCatalog()

    champo = catalog.get_cinema("Le Champo")
    assert champo is not None
    assert champo.cinema_id == "le-champo"
    assert champo.arrondissement == 5

    # Fuzzy match for typo
    louxor = catalog.get_cinema("Louxor Palais Cinema")
    assert louxor is not None
    assert louxor.cinema_id == "le-louxor"

    assert catalog.get_cinema("Nonexistent Tokyo Multiplex") is None
    suggestions = catalog.suggest_similar_cinemas("Champo")
    assert any("Champo" in name for name in suggestions)

    # Arrondissement resolution by postal code, French ordinal, neighborhood & metro
    arr5, _ = catalog.resolve_area("75005")
    assert arr5 is not None and arr5.number == 5

    arr11, _ = catalog.resolve_area("Bastille")
    assert arr11 is not None and arr11.number in {4, 11}

    arr12, _ = catalog.resolve_area("12e arrondissement")
    assert arr12 is not None and arr12.number == 12

    arr6, _ = catalog.resolve_area("Odéon")
    assert arr6 is not None and arr6.number == 6

    # Distance sanity check: Le Champo to Reflet Médicis (~40m on Rue Champollion)
    reflet = catalog.cinemas_by_id["reflet-medicis"]
    dist = haversine_meters(
        Coordinates(latitude=champo.latitude, longitude=champo.longitude),
        Coordinates(latitude=reflet.latitude, longitude=reflet.longitude),
    )
    assert 10 <= dist <= 150


def test_ticket_cost_pricing_engine_handles_passes_concessions_and_surcharges() -> None:
    catalog = ParisCatalog()
    champo = catalog.cinemas_by_id["le-champo"]
    wepler = catalog.cinemas_by_id["pathe-wepler"]
    cinematheque = catalog.cinemas_by_id["cinematheque-francaise"]

    # UGC Illimité solo at Le Champo: 0 EUR out-of-pocket
    ugc_solo = catalog.calculate_ticket_cost(champo, user_passes=[PassType.UGC_ILLIMITE])
    assert ugc_solo.recommended_pass_used == PassType.UGC_ILLIMITE
    assert ugc_solo.total_price_eur == 0.0
    assert ugc_solo.savings_vs_standard_eur == champo.standard_price_eur

    # UGC Illimité for party of 2: covers 1 holder + 1 student guest
    ugc_duo = catalog.calculate_ticket_cost(
        champo,
        user_passes=[PassType.UGC_ILLIMITE],
        party_size=2,
        concession_type=ConcessionType.STUDENT,
    )
    assert ugc_duo.total_price_eur == champo.concession_price_eur

    # Carte CIP prepaid pack is shareable across party of 2
    cip_duo = catalog.calculate_ticket_cost(
        champo,
        user_passes=[PassType.CARTE_CIP],
        party_size=2,
    )
    assert cip_duo.recommended_pass_used == PassType.CARTE_CIP
    assert cip_duo.total_price_eur == 16.0

    # Pathé CinéPass with IMAX supplement at Pathé Wepler
    pathe_imax = catalog.calculate_ticket_cost(
        wepler,
        user_passes=[PassType.PATHE_CINEPASS],
        format_tag="IMAX",
    )
    assert pathe_imax.recommended_pass_used == PassType.PATHE_CINEPASS
    assert pathe_imax.surcharge_eur == 5.5
    assert pathe_imax.total_price_eur == 5.5

    # Non-accepted pass falls back to morning rate with informative note
    mismatch = catalog.calculate_ticket_cost(
        cinematheque,
        user_passes=[PassType.UGC_ILLIMITE],
        is_morning=True,
    )
    assert mismatch.recommended_pass_used is None
    assert mismatch.total_price_eur == cinematheque.morning_price_eur
    assert any("None of your saved passes" in note for note in mismatch.pricing_notes)
