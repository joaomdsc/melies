"""Shared async HTTP clients for TMDB, Google Maps Platform, and Wikipedia APIs.

Enforces outbound domain allowlisting, strict timeouts, and typed error reporting
so tools always return actionable `ToolError` guidance instead of raw exceptions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx

from melies.config.secrets import SecretKey, SecretProvider

ALLOWED_EXTERNAL_DOMAINS: frozenset[str] = frozenset(
    {
        "api.themoviedb.org",
        "places.googleapis.com",
        "routes.googleapis.com",
        "maps.googleapis.com",
        "en.wikipedia.org",
        "fr.wikipedia.org",
        "cinematheque.fr",
        "www.cinematheque.fr",
        "forumdesimages.fr",
        "www.forumdesimages.fr",
        "allocine.fr",
        "www.allocine.fr",
        "paris-cine.info",
        "www.paris-cine.info",
        "mk2.com",
        "www.mk2.com",
        "ugc.fr",
        "www.ugc.fr",
        "pathe.fr",
        "www.pathe.fr",
        "cip-paris.fr",
        "www.cip-paris.fr",
    }
)


class ExternalAPIError(RuntimeError):
    """Structured exception raised by external API clients for clean ToolError conversion."""

    def __init__(
        self,
        *,
        error_code: str,
        message: str,
        retryable: bool,
        recovery_instruction: str,
    ) -> None:
        self.error_code = error_code
        self.message = message
        self.retryable = retryable
        self.recovery_instruction = recovery_instruction
        super().__init__(message)


def is_url_allowed(url: str) -> bool:
    """Return True if `url` uses HTTPS and targets an explicitly allowlisted host."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and host in ALLOWED_EXTERNAL_DOMAINS


def _assert_allowed_url(url: str) -> None:
    if not is_url_allowed(url):
        raise ExternalAPIError(
            error_code="URL_NOT_ALLOWLISTED",
            message=f"Outbound request blocked by domain allowlist: {url}",
            retryable=False,
            recovery_instruction=(
                "Only query approved cinema, TMDB, Wikipedia, or Google Maps APIs. "
                "Use the curated Paris catalog or authorized tools instead."
            ),
        )


def _classify_http_status(service: str, status_code: int) -> ExternalAPIError:
    if status_code in (401, 403):
        return ExternalAPIError(
            error_code=f"{service}_AUTH_ERROR",
            message=f"{service} API rejected credentials (HTTP {status_code}).",
            retryable=False,
            recovery_instruction=(
                f"Inform the user that live {service} credentials are unavailable or invalid "
                "and fall back to curated catalog / cinema knowledge."
            ),
        )
    if status_code == 404:
        return ExternalAPIError(
            error_code=f"{service}_NOT_FOUND",
            message=f"Requested resource was not found on {service} (HTTP 404).",
            retryable=False,
            recovery_instruction=(
                "Verify the title or person name spelling and try a broader query."
            ),
        )
    if status_code == 429:
        return ExternalAPIError(
            error_code=f"{service}_RATE_LIMITED",
            message=f"{service} API rate limit reached (HTTP 429).",
            retryable=True,
            recovery_instruction=(
                f"Wait briefly or answer using the curated Melies knowledge base without "
                f"repeating identical {service} calls."
            ),
        )
    return ExternalAPIError(
        error_code=f"{service}_UPSTREAM_ERROR",
        message=f"{service} API returned unexpected HTTP {status_code}.",
        retryable=status_code >= 500,
        recovery_instruction=(
            f"Retry once if needed, or fall back gracefully to Melies's curated Paris "
            f"catalog and inform the user that live {service} data is temporarily unavailable."
        ),
    )


@dataclass
class ExternalAPIClients:
    """Async HTTP client facade for TMDB, Wikipedia, and Google Maps Platform REST APIs."""

    secret_provider: SecretProvider
    timeout_seconds: float = 8.0
    http_client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self.http_client is None:
            self.http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout_seconds),
                headers={"User-Agent": "melies-paris-cinema-agent/0.1"},
            )
        return self.http_client

    async def close(self) -> None:
        """Close the shared async HTTP client if owned by this instance."""
        if self.http_client is not None:
            await self.http_client.aclose()
            self.http_client = None

    async def _request_json(
        self,
        *,
        service: str,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _assert_allowed_url(url)
        client = self._get_client()
        try:
            response = await client.request(
                method=method,
                url=url,
                params=params,
                headers=headers,
                json=json_body,
            )
        except httpx.TimeoutException as exc:
            raise ExternalAPIError(
                error_code=f"{service}_TIMEOUT",
                message=f"Request to {service} timed out after {self.timeout_seconds}s.",
                retryable=True,
                recovery_instruction=(
                    "Fall back to Melies's curated catalog or retry with a simpler query."
                ),
            ) from exc
        except httpx.HTTPError as exc:
            raise ExternalAPIError(
                error_code=f"{service}_NETWORK_ERROR",
                message=f"Network error contacting {service}: {type(exc).__name__}.",
                retryable=True,
                recovery_instruction=(
                    "Use curated local data and note live lookup could not connect."
                ),
            ) from exc

        if response.status_code >= 400:
            raise _classify_http_status(service, response.status_code)

        data: Any = response.json()
        return data if isinstance(data, dict) else {"results": data}

    # --- TMDB API v3 ---
    async def tmdb_get(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Issue an authenticated GET request to TMDB REST API v3."""
        api_key = self.secret_provider.get_secret(SecretKey.TMDB_API_KEY)
        if not api_key:
            raise ExternalAPIError(
                error_code="TMDB_API_KEY_MISSING",
                message="TMDB_API_KEY is not configured.",
                retryable=False,
                recovery_instruction=(
                    "Configure TMDB_API_KEY via Secret Manager or local .env, or switch to "
                    "MELIES_DATA_MODE=hybrid/fixture to use curated cinema fixtures."
                ),
            )
        url = f"https://api.themoviedb.org/3/{path.lstrip('/')}"
        query_params = dict(params or {})
        headers: dict[str, str] = {}
        # Support both TMDB v4 Read Access Bearer tokens and classic v3 API keys
        if len(api_key) > 40 and "." in api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        else:
            query_params["api_key"] = api_key
        return await self._request_json(
            service="TMDB",
            method="GET",
            url=url,
            params=query_params,
            headers=headers,
        )

    # --- Wikipedia REST Summary API (no API key required) ---
    async def wikipedia_summary(self, title: str, *, lang: str = "en") -> dict[str, Any]:
        """Fetch concise introductory summary from Wikipedia REST API v1."""
        safe_lang = "fr" if lang == "fr" else "en"
        encoded = quote(title.replace(" ", "_"), safe="")
        url = f"https://{safe_lang}.wikipedia.org/api/rest_v1/page/summary/{encoded}"
        return await self._request_json(service="WIKIPEDIA", method="GET", url=url)

    # --- Google Maps Platform REST APIs ---
    def _require_maps_key(self) -> str:
        api_key = self.secret_provider.get_secret(SecretKey.GOOGLE_MAPS_API_KEY)
        if not api_key:
            raise ExternalAPIError(
                error_code="GOOGLE_MAPS_API_KEY_MISSING",
                message="GOOGLE_MAPS_API_KEY is not configured.",
                retryable=False,
                recovery_instruction=(
                    "Configure GOOGLE_MAPS_API_KEY via Secret Manager or local .env, or use "
                    "MELIES_DATA_MODE=hybrid/fixture for curated Paris coordinates and routes."
                ),
            )
        return api_key

    async def google_maps_geocode(self, address: str) -> dict[str, Any]:
        """Geocode a Parisian neighborhood, metro hub, or landmark via Geocoding API."""
        api_key = self._require_maps_key()
        return await self._request_json(
            service="GOOGLE_MAPS",
            method="GET",
            url="https://maps.googleapis.com/maps/api/geocode/json",
            params={"address": f"{address}, Paris, France", "key": api_key},
        )

    async def google_maps_places_search(self, text_query: str) -> dict[str, Any]:
        """Search Parisian movie theatres via Google Maps Places API (New)."""
        api_key = self._require_maps_key()
        return await self._request_json(
            service="GOOGLE_MAPS",
            method="POST",
            url="https://places.googleapis.com/v1/places:searchText",
            headers={
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": (
                    "places.displayName,places.formattedAddress,places.location,"
                    "places.googleMapsUri"
                ),
            },
            json_body={
                "textQuery": text_query,
                "locationBias": {
                    "circle": {
                        "center": {"latitude": 48.8566, "longitude": 2.3522},
                        "radius": 10000.0,
                    }
                },
                "maxResultCount": 8,
            },
        )

    async def google_maps_compute_route(
        self,
        *,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
        travel_mode: str,
        departure_time_iso: str | None = None,
    ) -> dict[str, Any]:
        """Compute directions and ETA using Google Maps Routes API v2."""
        api_key = self._require_maps_key()
        mode_map = {
            "transit": "TRANSIT",
            "walking": "WALK",
            "bicycling": "BICYCLE",
            "driving": "DRIVE",
        }
        body: dict[str, Any] = {
            "origin": {"location": {"latLng": {"latitude": origin_lat, "longitude": origin_lon}}},
            "destination": {"location": {"latLng": {"latitude": dest_lat, "longitude": dest_lon}}},
            "travelMode": mode_map.get(travel_mode, "TRANSIT"),
            "languageCode": "en-US",
            "units": "METRIC",
        }
        if departure_time_iso and body["travelMode"] in {"TRANSIT", "DRIVE"}:
            body["departureTime"] = departure_time_iso

        return await self._request_json(
            service="GOOGLE_MAPS",
            method="POST",
            url="https://routes.googleapis.com/directions/v2:computeRoutes",
            headers={
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": (
                    "routes.distanceMeters,routes.duration,routes.polyline.encodedPolyline,"
                    "routes.legs.steps.navigationInstruction,routes.legs.steps.transitDetails"
                ),
            },
            json_body=body,
        )

    def build_static_map_url(
        self,
        *,
        center_lat: float,
        center_lon: float,
        markers: list[tuple[float, float]],
        zoom: int = 13,
    ) -> str | None:
        """Build a Google Static Maps URL when a Maps key is configured, else `None`."""
        api_key = self.secret_provider.get_secret(SecretKey.GOOGLE_MAPS_API_KEY)
        if not api_key:
            return None
        marker_spec = "|".join(f"{lat:.5f},{lon:.5f}" for lat, lon in markers[:12])
        params = {
            "center": f"{center_lat:.5f},{center_lon:.5f}",
            "zoom": str(zoom),
            "size": "640x400",
            "scale": "2",
            "markers": f"color:0xc84b31|{marker_spec}" if marker_spec else "",
            "key": api_key,
        }
        filtered = {k: v for k, v in params.items() if v}
        return f"https://maps.googleapis.com/maps/api/staticmap?{urlencode(filtered)}"
