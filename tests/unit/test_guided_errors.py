"""Unit tests verifying guided ToolError recovery across invalid inputs & upstream API errors."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from melies.config.settings import DataMode, MeliesSettings
from melies.tools import (
    ExternalAPIClients,
    calculate_outing_ticket_cost,
    calculate_route_to_cinema,
    create_tool_runtime,
    find_paris_screenings,
    generate_cinema_map_payload,
    get_cinema_details_and_pricing,
    get_movie_details,
    is_url_allowed,
    locate_paris_cinemas_by_area,
    reset_tool_runtime,
    search_director_filmography,
    set_tool_runtime,
)


def _assert_guided_error(payload: dict[str, Any], *, expected_code: str) -> None:
    assert payload["status"] == "error"
    assert payload["error_code"] == expected_code
    assert isinstance(payload["message"], str) and len(payload["message"]) >= 10
    assert isinstance(payload["retryable"], bool)
    assert (
        isinstance(payload["recovery_instruction"], str)
        and len(payload["recovery_instruction"]) >= 15
    )


async def test_validation_and_domain_errors_return_actionable_recovery(
    fixture_settings: MeliesSettings,
) -> None:
    runtime = create_tool_runtime(fixture_settings)
    await runtime.ensure_storage()
    set_tool_runtime(runtime)
    try:
        # Invalid Paris arrondissement (25 > 20)
        bad_arr = await find_paris_screenings(arrondissement=25)
        _assert_guided_error(bad_arr, expected_code="INVALID_TOOL_INPUT")
        assert "1 and 20" in bad_arr["recovery_instruction"]

        # Unknown cinema returns closest Paris cinema suggestions
        bad_cinema = await get_cinema_details_and_pricing("Champo Palace XYZ")
        _assert_guided_error(bad_cinema, expected_code="CINEMA_NOT_FOUND")
        assert "Champo" in bad_cinema["recovery_instruction"]

        # Invalid ticket calculation time_slot & pass
        bad_slot = await calculate_outing_ticket_cost(cinema_id="le-champo", time_slot="midnight")
        _assert_guided_error(bad_slot, expected_code="INVALID_TIME_SLOT")

        bad_pass = await calculate_outing_ticket_cost(
            cinema_id="le-champo",
            user_passes=["invalid_pass"],
        )
        _assert_guided_error(bad_pass, expected_code="INVALID_PASS_OR_CONCESSION")

        # Out-of-Paris area gracefully guides back to Paris arrondissements
        tokyo = await locate_paris_cinemas_by_area("Shibuya, Tokyo")
        _assert_guided_error(tokyo, expected_code="AREA_OUTSIDE_PARIS")
        assert "Paris" in tokyo["recovery_instruction"]

        # Invalid travel mode
        bad_mode = await calculate_route_to_cinema(
            origin="Bastille",
            cinema_id="le-champo",
            travel_mode="helicopter",
        )
        _assert_guided_error(bad_mode, expected_code="INVALID_TRAVEL_MODE")

        # Unresolvable cinema list for map payload
        bad_map = await generate_cinema_map_payload(cinema_ids=["nonexistent-cinema-99"])
        _assert_guided_error(bad_map, expected_code="CINEMA_NOT_FOUND")

        # Movie release year mismatch provides guided recovery
        year_mismatch = await get_movie_details("Cléo de 5 à 7", release_year=1999)
        _assert_guided_error(year_mismatch, expected_code="MOVIE_YEAR_MISMATCH")
    finally:
        await runtime.close()
        reset_tool_runtime()


async def test_live_mode_missing_keys_and_upstream_http_errors_return_guided_tool_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)

    # 1. Missing API keys in live mode
    no_key_settings = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        MELIES_DATA_MODE=DataMode.LIVE,
        MELIES_SQLITE_PATH=tmp_path / "live_nokeys.db",
    )
    runtime_nokeys = create_tool_runtime(no_key_settings)
    set_tool_runtime(runtime_nokeys)
    try:
        missing_tmdb = await search_director_filmography("Agnès Varda")
        _assert_guided_error(missing_tmdb, expected_code="TMDB_API_KEY_MISSING")

        missing_maps = await calculate_route_to_cinema(origin="Bastille", cinema_id="le-champo")
        _assert_guided_error(missing_maps, expected_code="GOOGLE_MAPS_API_KEY_MISSING")
    finally:
        await runtime_nokeys.close()
        reset_tool_runtime()

    # 2. Upstream HTTP 429, 500, and 403 handled cleanly via respx
    live_settings = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        MELIES_DATA_MODE=DataMode.LIVE,
        MELIES_SQLITE_PATH=tmp_path / "live_errors.db",
        TMDB_API_KEY=SecretStr("test-tmdb-key"),
        GOOGLE_MAPS_API_KEY=SecretStr("test-maps-key"),
    )

    with respx.mock(assert_all_called=False) as mock_router:
        mock_router.get("https://api.themoviedb.org/3/search/person").mock(
            return_value=httpx.Response(429)
        )
        mock_router.get("https://api.themoviedb.org/3/search/movie").mock(
            return_value=httpx.Response(500)
        )
        mock_router.post("https://routes.googleapis.com/directions/v2:computeRoutes").mock(
            return_value=httpx.Response(403)
        )

        runtime_live = create_tool_runtime(live_settings)
        set_tool_runtime(runtime_live)
        try:
            rate_limited = await search_director_filmography("Agnès Varda")
            _assert_guided_error(rate_limited, expected_code="TMDB_RATE_LIMITED")
            assert rate_limited["retryable"] is True

            upstream_500 = await get_movie_details("Cléo de 5 à 7")
            _assert_guided_error(upstream_500, expected_code="TMDB_UPSTREAM_ERROR")
            assert upstream_500["retryable"] is True

            maps_403 = await calculate_route_to_cinema(origin="Bastille", cinema_id="le-champo")
            _assert_guided_error(maps_403, expected_code="GOOGLE_MAPS_AUTH_ERROR")
            assert maps_403["retryable"] is False
        finally:
            await runtime_live.close()
            reset_tool_runtime()


async def test_outbound_url_domain_allowlist_blocks_unapproved_hosts(
    fixture_settings: MeliesSettings,
) -> None:
    assert is_url_allowed("https://api.themoviedb.org/3/search/movie") is True
    assert is_url_allowed("https://routes.googleapis.com/directions/v2:computeRoutes") is True
    assert is_url_allowed("http://api.themoviedb.org/3/search/movie") is False
    assert is_url_allowed("https://evil.example.com/steal") is False

    runtime = create_tool_runtime(fixture_settings)
    clients = ExternalAPIClients(secret_provider=runtime.secret_provider)
    with pytest.raises(Exception, match="domain allowlist"):
        await clients._request_json(
            service="TEST",
            method="GET",
            url="https://unapproved-host.invalid/data",
        )
    await clients.close()
