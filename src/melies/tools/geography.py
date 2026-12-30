"""Geography and Google Maps ADK tools for Paris arrondissements, routes, and map payloads."""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import quote_plus

from google.adk.tools import ToolContext
from pydantic import BaseModel, Field, ValidationError

from melies.config.secrets import SecretKey
from melies.config.settings import DataMode
from melies.data.catalog import haversine_meters, normalize_text
from melies.schemas.common import (
    CinemaCategory,
    DataFreshness,
    PassType,
    StrictToolInput,
    TravelMode,
)
from melies.schemas.geography import (
    Coordinates,
    GeoJSONFeature,
    LocatedCinema,
    MapPayload,
    RouteDetails,
)
from melies.tools._clients import ExternalAPIError
from melies.tools._runtime import (
    api_tool_error,
    get_tool_runtime,
    make_tool_error,
    tool_contract,
    validation_tool_error,
)

# Realistic average Paris door-to-door speeds (meters/minute) for Haversine fallback.
_PARIS_SPEED_M_PER_MIN: dict[TravelMode, float] = {
    TravelMode.WALKING: 78.0,
    TravelMode.BICYCLING: 210.0,
    TravelMode.TRANSIT: 260.0,
    TravelMode.DRIVING: 240.0,
}

# Paris bounding box for sanity validation when geocoding via Google Maps.
_PARIS_LAT_BOUNDS = (48.75, 48.95)
_PARIS_LON_BOUNDS = (2.20, 2.50)


class LocateCinemasByAreaInput(StrictToolInput):
    """Input schema for `locate_paris_cinemas_by_area`."""

    area_query: str = Field(..., min_length=1, max_length=120)
    category: CinemaCategory | None = None
    accepted_pass: PassType | None = None
    pmr_only: bool = False
    max_results: int = Field(default=8, ge=1, le=20)


class LocateCinemasByAreaOutput(BaseModel):
    """Output schema for `locate_paris_cinemas_by_area`."""

    status: Literal["ok"] = "ok"
    area_query: str
    resolved_arrondissement: int = Field(..., ge=1, le=20)
    arrondissement_label: str
    area_center: Coordinates
    cinemas: list[LocatedCinema]
    source: DataFreshness


class CalculateRouteInput(StrictToolInput):
    """Input schema for `calculate_route_to_cinema`."""

    origin: str = Field(..., min_length=2, max_length=120)
    cinema_id: str = Field(..., min_length=2, max_length=80)
    travel_mode: TravelMode = TravelMode.TRANSIT
    departure_time_iso: str | None = Field(default=None, max_length=40)


class GenerateMapPayloadInput(StrictToolInput):
    """Input schema for `generate_cinema_map_payload`."""

    cinema_ids: list[str] = Field(..., min_length=1, max_length=15)
    origin_label: str | None = Field(default=None, max_length=100)
    origin_latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    origin_longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    route_polyline: list[list[float]] | None = None
    highlight_arrondissement: int | None = Field(default=None, ge=1, le=20)


def _decode_encoded_polyline(encoded: str) -> list[tuple[float, float]]:
    """Decode a Google Maps encoded polyline string into `(lat, lon)` tuples."""
    coords: list[tuple[float, float]] = []
    index = 0
    lat = 0
    lng = 0
    length = len(encoded)
    while index < length:
        for is_lng in (False, True):
            result = 0
            shift = 0
            while index < length:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lng:
                lng += delta
            else:
                lat += delta
        coords.append((round(lat / 1e5, 6), round(lng / 1e5, 6)))
    return coords


def _parse_google_duration_minutes(duration_raw: str | None, fallback_minutes: int) -> int:
    if not duration_raw:
        return max(1, fallback_minutes)
    cleaned = duration_raw.strip().rstrip("s")
    if cleaned.isdigit():
        return max(1, round(int(cleaned) / 60.0))
    return max(1, fallback_minutes)


def _build_google_maps_directions_url(
    *,
    origin_label: str,
    dest_lat: float,
    dest_lon: float,
    travel_mode: TravelMode,
) -> str:
    return (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={quote_plus(f'{origin_label}, Paris, France')}"
        f"&destination={dest_lat:.6f},{dest_lon:.6f}"
        f"&travelmode={travel_mode.value}"
    )


def _is_in_paris(lat: float, lon: float) -> bool:
    return (
        _PARIS_LAT_BOUNDS[0] <= lat <= _PARIS_LAT_BOUNDS[1]
        and _PARIS_LON_BOUNDS[0] <= lon <= _PARIS_LON_BOUNDS[1]
    )


@tool_contract(
    input_schema=LocateCinemasByAreaInput,
    output_schema=LocateCinemasByAreaOutput,
)
async def locate_paris_cinemas_by_area(
    area_query: str,
    category: str | None = None,
    accepted_pass: str | None = None,
    pmr_only: bool = False,
    max_results: int = 8,
) -> dict[str, Any]:
    """Locate Parisian cinemas in or near an arrondissement, neighborhood, or metro hub.

    Resolves Paris arrondissements (1-20), postal codes (`75001`-`75020`), neighborhoods
    (*Quartier Latin*, *Bastille*, *Montmartre*, *Odéon*, *Le Marais*), and major metro
    stations, ranking theatres by proximity with exact coordinates and metro access.

    Args:
        area_query: Paris arrondissement (e.g. "5e", "11", "75006"), neighborhood
            (e.g. "Quartier Latin", "Bastille"), or metro station (e.g. "Odéon").
        category: Optional theatre type filter: "cinematheque", "art_et_essai",
            "independent", or "multiplex".
        accepted_pass: Optional fidelity pass filter ("ugc_illimite", "pathe_cinepass",
            "carte_cip", "cinematheque_libre_pass").
        pmr_only: If True, return only wheelchair-accessible (PMR) cinemas.
        max_results: Maximum number of cinemas to return (1-20, default 8).

    Returns:
        A `LocateCinemasByAreaOutput` JSON dict with resolved arrondissement metadata,
        coordinates, and distance-ranked `cinemas`; or a guided `ToolError` dict if
        the area is outside Paris or unrecognized.
    """
    try:
        args = LocateCinemasByAreaInput(
            area_query=area_query,
            category=CinemaCategory(category.lower()) if isinstance(category, str) else category,
            accepted_pass=PassType(accepted_pass.lower())
            if isinstance(accepted_pass, str)
            else accepted_pass,
            pmr_only=pmr_only,
            max_results=max_results,
        )
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            return validation_tool_error(
                exc,
                recovery_hint=(
                    "Provide a Parisian arrondissement (1-20), neighborhood, or metro name, "
                    "and max_results between 1 and 20."
                ),
            )
        return make_tool_error(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid cinema category or pass filter: {exc}",
            retryable=True,
            recovery_instruction=(
                "Valid categories: cinematheque, art_et_essai, independent, multiplex. "
                "Valid passes: ugc_illimite, pathe_cinepass, carte_cip, cinematheque_libre_pass."
            ),
        )

    runtime = get_tool_runtime()
    arr, center = runtime.catalog.resolve_area(args.area_query)
    source = DataFreshness.CURATED_CATALOG

    # Optional Google Maps Geocoding fallback in live/hybrid mode for unlisted Paris landmarks
    has_maps_key = runtime.secret_provider.get_secret(SecretKey.GOOGLE_MAPS_API_KEY) is not None
    if arr is None and (
        runtime.settings.data_mode == DataMode.LIVE
        or (runtime.settings.data_mode == DataMode.HYBRID and has_maps_key)
    ):
        try:
            geo = await runtime.http_clients.google_maps_geocode(args.area_query)
            geo_results = geo.get("results") or []
            if geo_results:
                loc = geo_results[0]["geometry"]["location"]
                lat, lon = float(loc["lat"]), float(loc["lng"])
                if _is_in_paris(lat, lon):
                    center = Coordinates(latitude=lat, longitude=lon)
                    arr = min(
                        runtime.catalog.arrondissements,
                        key=lambda a: haversine_meters(a.center, center),
                    )
                    source = DataFreshness.LIVE_API
        except ExternalAPIError as exc:
            if runtime.settings.data_mode == DataMode.LIVE:
                return api_tool_error(exc)

    if arr is None or center is None:
        return make_tool_error(
            error_code="AREA_OUTSIDE_PARIS",
            message=f"Could not resolve '{args.area_query}' to a Paris arrondissement or area.",
            retryable=True,
            recovery_instruction=(
                "Melies specializes exclusively in Paris (arrondissements 1er to 20e). "
                "Ask the user for a Paris arrondissement (e.g. '5e', '11e'), neighborhood "
                "('Quartier Latin', 'Bastille', 'Montmartre'), or metro station."
            ),
        )

    target_arrs = {arr.number, *arr.adjacent_arrondissements}
    located: list[LocatedCinema] = []
    for cinema in runtime.catalog.cinemas:
        if args.category and cinema.category != args.category:
            continue
        if args.accepted_pass and args.accepted_pass not in cinema.accepted_passes:
            continue
        if args.pmr_only and not cinema.pmr_accessible:
            continue
        coords = Coordinates(latitude=cinema.latitude, longitude=cinema.longitude)
        dist_m = haversine_meters(center, coords)
        located.append(
            LocatedCinema(
                cinema_id=cinema.cinema_id,
                name=cinema.name,
                category=cinema.category,
                arrondissement=cinema.arrondissement,
                neighborhood=cinema.neighborhood,
                public_address=cinema.public_address,
                coordinates=coords,
                nearest_metros=cinema.nearest_metros,
                accepted_passes=cinema.accepted_passes,
                pmr_accessible=cinema.pmr_accessible,
                distance_meters=dist_m,
            )
        )

    # Prioritize exact arrondissement first, then adjacent arrondissements, ordered by distance
    located.sort(
        key=lambda c: (
            0 if c.arrondissement == arr.number else (1 if c.arrondissement in target_arrs else 2),
            c.distance_meters,
        )
    )
    return LocateCinemasByAreaOutput(
        area_query=args.area_query,
        resolved_arrondissement=arr.number,
        arrondissement_label=arr.label,
        area_center=center,
        cinemas=located[: args.max_results],
        source=source,
    ).model_dump(mode="json")


@tool_contract(
    input_schema=CalculateRouteInput,
    output_schema=RouteDetails,
)
async def calculate_route_to_cinema(
    origin: str,
    cinema_id: str,
    travel_mode: str = "transit",
    departure_time_iso: str | None = None,
) -> dict[str, Any]:
    """Calculate distance, ETA, and step-by-step Paris directions to a target cinema.

    Uses Google Maps Routes API v2 in `live`/`hybrid` mode (when `GOOGLE_MAPS_API_KEY`
    is configured) and falls back cleanly to curated Paris transit fixtures and
    Haversine estimates in `fixture` mode or when offline.

    Args:
        origin: PII-safe Parisian starting area, arrondissement, or metro station
            (e.g. "Bastille", "Odéon", "11e", "Châtelet"). Do not pass exact personal
            street numbers.
        cinema_id: Destination cinema ID or name (e.g. "le-champo", "le-louxor").
        travel_mode: Transport mode: "transit", "walking", "bicycling", or "driving"
            (default "transit").
        departure_time_iso: Optional RFC-3339 departure timestamp for transit schedules.

    Returns:
        A `RouteDetails` JSON dict containing `distance_meters`, `duration_minutes`,
        `transit_summary`, `step_directions`, `polyline_coords`, and a direct
        `google_maps_directions_url`; or a guided `ToolError` dict.
    """
    try:
        args = CalculateRouteInput(
            origin=origin,
            cinema_id=cinema_id,
            travel_mode=TravelMode(travel_mode.lower())
            if isinstance(travel_mode, str)
            else travel_mode,
            departure_time_iso=departure_time_iso,
        )
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            return validation_tool_error(
                exc,
                recovery_hint=(
                    "Provide a Parisian origin area/metro, a valid cinema_id, and travel_mode "
                    "in {transit, walking, bicycling, driving}."
                ),
            )
        return make_tool_error(
            error_code="INVALID_TRAVEL_MODE",
            message=f"Unsupported travel_mode '{travel_mode}'.",
            retryable=True,
            recovery_instruction="Choose travel_mode from: transit, walking, bicycling, driving.",
        )

    runtime = get_tool_runtime()
    cinema = runtime.catalog.get_cinema(args.cinema_id)
    if cinema is None:
        suggestions = runtime.catalog.suggest_similar_cinemas(args.cinema_id)
        return make_tool_error(
            error_code="CINEMA_NOT_FOUND",
            message=f"Destination cinema '{args.cinema_id}' was not found in Paris.",
            retryable=True,
            recovery_instruction=(
                f"Retry with a valid cinema_id. Closest matches: {', '.join(suggestions)}."
            ),
        )

    # Scrub any accidentally included personal street numbers before logging/external calls
    safe_origin = runtime.redactor.redact_text(args.origin)
    arr, origin_coords = runtime.catalog.resolve_area(args.origin)
    if origin_coords is None:
        return make_tool_error(
            error_code="ORIGIN_OUTSIDE_PARIS",
            message=f"Could not locate Parisian starting area '{safe_origin}'.",
            retryable=True,
            recovery_instruction=(
                "Use a Paris arrondissement (e.g. '11e'), neighborhood ('Bastille', 'Odéon'), "
                "or major metro station ('Châtelet', 'République') as the route origin."
            ),
        )

    dest_coords = Coordinates(latitude=cinema.latitude, longitude=cinema.longitude)
    maps_url = _build_google_maps_directions_url(
        origin_label=safe_origin,
        dest_lat=cinema.latitude,
        dest_lon=cinema.longitude,
        travel_mode=args.travel_mode,
    )

    mode = runtime.settings.data_mode
    has_maps_key = runtime.secret_provider.get_secret(SecretKey.GOOGLE_MAPS_API_KEY) is not None

    if mode == DataMode.LIVE or (mode == DataMode.HYBRID and has_maps_key):
        try:
            route_data = await runtime.http_clients.google_maps_compute_route(
                origin_lat=origin_coords.latitude,
                origin_lon=origin_coords.longitude,
                dest_lat=dest_coords.latitude,
                dest_lon=dest_coords.longitude,
                travel_mode=args.travel_mode.value,
                departure_time_iso=args.departure_time_iso,
            )
            routes = route_data.get("routes") or []
            if routes:
                best = routes[0]
                dist_m = int(
                    best.get("distanceMeters") or haversine_meters(origin_coords, dest_coords)
                )
                est_mins = max(1, round(dist_m / _PARIS_SPEED_M_PER_MIN[args.travel_mode]))
                duration_mins = _parse_google_duration_minutes(best.get("duration"), est_mins)

                encoded = (best.get("polyline") or {}).get("encodedPolyline")
                polyline = (
                    _decode_encoded_polyline(str(encoded))
                    if encoded
                    else [
                        (origin_coords.latitude, origin_coords.longitude),
                        (dest_coords.latitude, dest_coords.longitude),
                    ]
                )

                steps: list[str] = []
                for leg in best.get("legs") or []:
                    for step in leg.get("steps") or []:
                        instr = (step.get("navigationInstruction") or {}).get("instructions")
                        if instr:
                            steps.append(str(instr))
                if not steps:
                    steps = [
                        f"Travel via {args.travel_mode.value} from {safe_origin} to {cinema.name} "
                        f"({cinema.public_address})."
                    ]

                return RouteDetails(
                    origin=safe_origin,
                    cinema_id=cinema.cinema_id,
                    cinema_name=cinema.name,
                    travel_mode=args.travel_mode,
                    distance_meters=dist_m,
                    duration_minutes=duration_mins,
                    transit_summary=(
                        f"{duration_mins} min by {args.travel_mode.value} "
                        f"(nearest metro: {', '.join(cinema.nearest_metros[:2])})"
                    ),
                    step_directions=steps[:10],
                    polyline_coords=polyline,
                    google_maps_directions_url=maps_url,
                    source=DataFreshness.LIVE_API,
                ).model_dump(mode="json")
        except ExternalAPIError as exc:
            if mode == DataMode.LIVE:
                return api_tool_error(exc)

    # Check deterministic Paris fixture routes first
    origin_key = normalize_text(args.origin).split()[0] if normalize_text(args.origin) else ""
    fixture_key = f"{origin_key}::{cinema.cinema_id}::{args.travel_mode.value}"
    fixture_route = runtime.catalog.fixture_routes.get(fixture_key)
    if fixture_route is not None:
        return RouteDetails(
            origin=safe_origin,
            cinema_id=cinema.cinema_id,
            cinema_name=cinema.name,
            travel_mode=args.travel_mode,
            distance_meters=int(fixture_route["distance_meters"]),
            duration_minutes=int(fixture_route["duration_minutes"]),
            transit_summary=str(fixture_route["transit_summary"]),
            step_directions=[str(s) for s in fixture_route["step_directions"]],
            polyline_coords=[(float(p[0]), float(p[1])) for p in fixture_route["polyline_coords"]],
            google_maps_directions_url=maps_url,
            source=DataFreshness.DETERMINISTIC_FIXTURE,
        ).model_dump(mode="json")

    # Deterministic Haversine estimate fallback (works for any Paris origin <-> cinema pair)
    straight_m = haversine_meters(origin_coords, dest_coords)
    # Apply Parisian street/metro routing factor (~1.25x straight-line distance)
    routed_m = max(120, round(straight_m * 1.25))
    overhead_min = 5 if args.travel_mode == TravelMode.TRANSIT else 1
    duration_min = max(2, round(routed_m / _PARIS_SPEED_M_PER_MIN[args.travel_mode]) + overhead_min)
    metros = ", ".join(cinema.nearest_metros[:2]) if cinema.nearest_metros else "nearby metro"
    area_hint = arr.label if arr else safe_origin

    return RouteDetails(
        origin=safe_origin,
        cinema_id=cinema.cinema_id,
        cinema_name=cinema.name,
        travel_mode=args.travel_mode,
        distance_meters=routed_m,
        duration_minutes=duration_min,
        transit_summary=(
            f"Estimated {duration_min} min ({routed_m / 1000:.1f} km) via {args.travel_mode.value} "
            f"from {area_hint}; alight at {metros}."
        ),
        step_directions=[
            f"Depart from {safe_origin} toward {cinema.neighborhood} ({cinema.arrondissement}e).",
            f"Head for {cinema.name} at {cinema.public_address} (nearest stops: {metros}).",
        ],
        polyline_coords=[
            (origin_coords.latitude, origin_coords.longitude),
            (dest_coords.latitude, dest_coords.longitude),
        ],
        google_maps_directions_url=maps_url,
        source=DataFreshness.CURATED_CATALOG,
    ).model_dump(mode="json")


@tool_contract(
    input_schema=GenerateMapPayloadInput,
    output_schema=MapPayload,
)
async def generate_cinema_map_payload(
    cinema_ids: list[str],
    origin_label: str | None = None,
    origin_latitude: float | None = None,
    origin_longitude: float | None = None,
    route_polyline: list[list[float]] | None = None,
    highlight_arrondissement: int | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Generate a GeoJSON `MapPayload` for rendering Paris cinemas and routes in the Web UI.

    Consumed identically by Google Maps JS API and Leaflet/OpenStreetMap tiles. Also
    stores the payload in `tool_context.state["temp:latest_map_payload"]` so FastAPI SSE
    streams push live map updates to the browser automatically.

    Args:
        cinema_ids: List of 1-15 Paris cinema IDs or names to pin on the map
            (e.g. `["le-champo", "reflet-medicis"]`).
        origin_label: Optional label for the user's starting area/metro pin (e.g. "Odéon").
        origin_latitude: Optional starting latitude (-90..90).
        origin_longitude: Optional starting longitude (-180..180).
        route_polyline: Optional ordered list of `[latitude, longitude]` route waypoints.
        highlight_arrondissement: Optional Paris arrondissement number (1-20) to emphasize.

    Returns:
        A `MapPayload` GeoJSON `FeatureCollection` dict with cinema pins, optional origin
        marker, route `LineString`, map center/zoom, and optional Static Maps URL; or a
        guided `ToolError` dict if no valid cinemas were resolved.
    """
    try:
        args = GenerateMapPayloadInput(
            cinema_ids=cinema_ids,
            origin_label=origin_label,
            origin_latitude=origin_latitude,
            origin_longitude=origin_longitude,
            route_polyline=route_polyline,
            highlight_arrondissement=highlight_arrondissement,
        )
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint=(
                "Pass 1-15 valid Paris cinema_ids, valid WGS-84 coordinates if provided, "
                "and highlight_arrondissement between 1 and 20."
            ),
        )

    runtime = get_tool_runtime()
    resolved = []
    missing: list[str] = []
    for raw_id in args.cinema_ids:
        cinema = runtime.catalog.get_cinema(raw_id)
        if cinema is not None:
            resolved.append(cinema)
        else:
            missing.append(raw_id)

    if not resolved:
        return make_tool_error(
            error_code="CINEMA_NOT_FOUND",
            message=f"None of the requested cinemas could be mapped: {', '.join(missing)}.",
            retryable=True,
            recovery_instruction=(
                "Call `locate_paris_cinemas_by_area` first to obtain valid Paris cinema_ids "
                "before calling `generate_cinema_map_payload`."
            ),
        )

    features: list[GeoJSONFeature] = []
    marker_coords: list[tuple[float, float]] = []

    for cinema in resolved:
        marker_coords.append((cinema.latitude, cinema.longitude))
        directions_url = _build_google_maps_directions_url(
            origin_label=args.origin_label or "Paris",
            dest_lat=cinema.latitude,
            dest_lon=cinema.longitude,
            travel_mode=TravelMode.TRANSIT,
        )
        features.append(
            GeoJSONFeature(
                geometry={
                    "type": "Point",
                    "coordinates": [cinema.longitude, cinema.latitude],
                },
                properties={
                    "kind": "cinema",
                    "cinema_id": cinema.cinema_id,
                    "name": cinema.name,
                    "category": cinema.category.value,
                    "arrondissement": cinema.arrondissement,
                    "neighborhood": cinema.neighborhood,
                    "public_address": cinema.public_address,
                    "nearest_metros": cinema.nearest_metros,
                    "accepted_passes": [p.value for p in cinema.accepted_passes],
                    "standard_price_eur": cinema.standard_price_eur,
                    "directions_url": directions_url,
                },
            )
        )

    if args.origin_latitude is not None and args.origin_longitude is not None:
        marker_coords.append((args.origin_latitude, args.origin_longitude))
        features.append(
            GeoJSONFeature(
                geometry={
                    "type": "Point",
                    "coordinates": [args.origin_longitude, args.origin_latitude],
                },
                properties={
                    "kind": "origin",
                    "name": runtime.redactor.redact_text(args.origin_label or "Starting area"),
                },
            )
        )

    if args.route_polyline and len(args.route_polyline) >= 2:
        geojson_line = [[float(pt[1]), float(pt[0])] for pt in args.route_polyline if len(pt) >= 2]
        if len(geojson_line) >= 2:
            features.append(
                GeoJSONFeature(
                    geometry={"type": "LineString", "coordinates": geojson_line},
                    properties={"kind": "route"},
                )
            )

    center_lat = sum(pt[0] for pt in marker_coords) / len(marker_coords)
    center_lon = sum(pt[1] for pt in marker_coords) / len(marker_coords)
    zoom = 15 if len(resolved) == 1 and not args.route_polyline else 13

    static_url = runtime.http_clients.build_static_map_url(
        center_lat=center_lat,
        center_lon=center_lon,
        markers=marker_coords,
        zoom=zoom,
    )

    payload = MapPayload(
        center=Coordinates(latitude=round(center_lat, 6), longitude=round(center_lon, 6)),
        zoom=zoom,
        highlight_arrondissement=args.highlight_arrondissement,
        features=features,
        static_map_url=static_url,
    ).model_dump(mode="json")

    if tool_context is not None:
        tool_context.state["temp:latest_map_payload"] = payload

    return payload
