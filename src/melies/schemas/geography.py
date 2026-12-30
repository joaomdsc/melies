"""Pydantic v2 schemas for Paris geography, Google Maps routing, and GeoJSON payloads."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from melies.schemas.common import CinemaCategory, DataFreshness, PassType, TravelMode


class Coordinates(BaseModel):
    """WGS-84 geographic coordinates."""

    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)


class ArrondissementRecord(BaseModel):
    """Authoritative geographic metadata for one of Paris's 20 arrondissements."""

    number: int = Field(..., ge=1, le=20)
    label: str
    postal_code: str = Field(..., pattern=r"^750(0[1-9]|1\d|20)$")
    center: Coordinates
    neighborhoods: list[str]
    adjacent_arrondissements: list[int]
    major_hubs: list[str]


class LocatedCinema(BaseModel):
    """A cinema located relative to a target Paris arrondissement or area."""

    cinema_id: str
    name: str
    category: CinemaCategory
    arrondissement: int = Field(..., ge=1, le=20)
    neighborhood: str
    public_address: str
    coordinates: Coordinates
    nearest_metros: list[str]
    accepted_passes: list[PassType]
    pmr_accessible: bool
    distance_meters: int = Field(..., ge=0)


class RouteDetails(BaseModel):
    """Directions and ETA from a Paris origin area/metro to a target cinema."""

    status: Literal["ok"] = "ok"
    origin: str
    cinema_id: str
    cinema_name: str
    travel_mode: TravelMode
    distance_meters: int = Field(..., ge=0)
    duration_minutes: int = Field(..., ge=1)
    transit_summary: str
    step_directions: list[str]
    polyline_coords: list[tuple[float, float]] = Field(
        default_factory=list,
        description="Ordered (latitude, longitude) waypoints for map rendering.",
    )
    google_maps_directions_url: str
    source: DataFreshness


class GeoJSONFeature(BaseModel):
    """GeoJSON Feature representing a cinema marker, origin pin, or route polyline."""

    type: Literal["Feature"] = "Feature"
    geometry: dict[str, Any]
    properties: dict[str, Any] = Field(default_factory=dict)


class MapPayload(BaseModel):
    """Shared GeoJSON payload consumed identically by Google Maps JS and Leaflet/OSM."""

    status: Literal["ok"] = "ok"
    type: Literal["FeatureCollection"] = "FeatureCollection"
    center: Coordinates
    zoom: int = Field(default=13, ge=10, le=18)
    highlight_arrondissement: int | None = Field(default=None, ge=1, le=20)
    features: list[GeoJSONFeature] = Field(default_factory=list)
    static_map_url: str | None = None
