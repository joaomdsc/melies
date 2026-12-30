"""Pydantic v2 schemas for movies, Paris cinemas, screenings, pricing, and outings."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from melies.schemas.common import (
    AudioVersion,
    CinemaCategory,
    DataFreshness,
    EventCategory,
    PassType,
    TravelMode,
    VostfrPolicy,
)


class CinemaRecord(BaseModel):
    """Authoritative metadata for a Parisian movie theatre."""

    cinema_id: str = Field(..., description="Stable kebab-case identifier (e.g. 'le-champo').")
    name: str
    category: CinemaCategory
    arrondissement: int = Field(..., ge=1, le=20)
    neighborhood: str
    public_address: str
    latitude: float = Field(..., ge=48.75, le=48.95)
    longitude: float = Field(..., ge=2.20, le=2.50)
    nearest_metros: list[str] = Field(default_factory=list)
    accepted_passes: list[PassType] = Field(default_factory=list)
    standard_price_eur: float = Field(..., gt=0)
    concession_price_eur: float = Field(..., gt=0)
    morning_price_eur: float = Field(..., gt=0)
    vostfr_policy: VostfrPolicy
    formats: list[str] = Field(default_factory=list)
    pmr_accessible: bool = True
    booking_url: str
    editorial_notes: str


class PassRule(BaseModel):
    """Pricing and eligibility rule for a Paris cinema subscription or fidelity card."""

    pass_type: PassType
    display_name: str
    monthly_or_pack_price_eur: float = Field(..., gt=0)
    billing_model: Literal["monthly_subscription", "prepaid_pack", "annual_subscription"]
    per_screening_effective_eur: float = Field(..., ge=0)
    accepted_networks: list[str]
    format_surcharges_eur: dict[str, float] = Field(default_factory=dict)
    notes: str


class ConcessionRule(BaseModel):
    """Discount policy for student, under-26, senior, or morning screenings."""

    concession_id: str
    display_name: str
    eligibility: str
    typical_discount_note: str


class PricingCatalog(BaseModel):
    """Structured pricing reference loaded from `passes_and_pricing.json`."""

    passes: list[PassRule]
    concessions: list[ConcessionRule]
    format_surcharges_eur: dict[str, float] = Field(default_factory=dict)


class FilmSummary(BaseModel):
    """Compact representation of a film in a filmography or recommendation list."""

    tmdb_id: int | None = None
    title: str
    original_title: str | None = None
    release_year: int | None = None
    genres: list[str] = Field(default_factory=list)
    director: str | None = None
    character: str | None = None
    overview_snippet: str | None = None


class DirectorFilmography(BaseModel):
    """Structured filmography lookup result for a film director."""

    status: Literal["ok"] = "ok"
    director: str
    biography_snippet: str
    films: list[FilmSummary]
    source: DataFreshness


class ActorFilmography(BaseModel):
    """Structured filmography lookup result for a film actor."""

    status: Literal["ok"] = "ok"
    actor: str
    biography_snippet: str
    films: list[FilmSummary]
    source: DataFreshness


class MovieDetails(BaseModel):
    """Detailed film metadata from TMDB or deterministic fixture."""

    status: Literal["ok"] = "ok"
    tmdb_id: int | None = None
    title: str
    original_title: str
    release_year: int | None = None
    runtime_minutes: int | None = None
    directors: list[str] = Field(default_factory=list)
    top_cast: list[str] = Field(default_factory=list)
    genres: list[str] = Field(default_factory=list)
    origin_countries: list[str] = Field(default_factory=list)
    original_language: str | None = None
    overview: str = ""
    source: DataFreshness


class CinemaMovementInfo(BaseModel):
    """Historical overview of a cinema movement, national wave, or genre."""

    status: Literal["ok"] = "ok"
    movement_name: str
    era: str
    countries: list[str]
    summary: str
    key_directors: list[str]
    essential_films: list[str]
    source_attribution: str
    source: DataFreshness


class ScreeningItem(BaseModel):
    """A single movie screening in a Parisian theatre."""

    screening_id: str
    movie_title: str
    original_title: str | None = None
    director: str
    cast: list[str] = Field(default_factory=list)
    genres: list[str] = Field(default_factory=list)
    cinema_id: str
    cinema_name: str
    arrondissement: int = Field(..., ge=1, le=20)
    date_iso: str
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    version: AudioVersion
    format_tag: str = "standard"
    is_premiere: bool = False
    is_festival: bool = False
    festival_name: str | None = None
    accepted_passes: list[PassType] = Field(default_factory=list)
    source_freshness: DataFreshness


class ParisCinemaEvent(BaseModel):
    """Festival, retrospective, or avant-première happening in Paris."""

    event_id: str
    name: str
    category: EventCategory
    venue_cinema_id: str | None = None
    venue_name: str
    arrondissement: int = Field(..., ge=1, le=20)
    date_from: str
    date_to: str
    highlight_films: list[str]
    pass_eligibility: list[PassType] = Field(default_factory=list)
    description: str
    booking_url: str
    source_freshness: DataFreshness


class TicketCostBreakdown(BaseModel):
    """Deterministic ticket price computation for a Paris cinema screening."""

    status: Literal["ok"] = "ok"
    cinema_id: str
    cinema_name: str
    party_size: int = Field(..., ge=1)
    recommended_pass_used: PassType | None = None
    unit_price_eur: float = Field(..., ge=0)
    surcharge_eur: float = Field(..., ge=0)
    total_price_eur: float = Field(..., ge=0)
    standard_reference_total_eur: float = Field(..., ge=0)
    savings_vs_standard_eur: float = Field(..., ge=0)
    pricing_notes: list[str] = Field(default_factory=list)


class OutingScreeningItem(BaseModel):
    """A screening selected for a user's finalized single or double-feature outing."""

    movie_title: str
    cinema_id: str
    cinema_name: str
    arrondissement: int = Field(..., ge=1, le=20)
    date_iso: str
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    version: AudioVersion = AudioVersion.VOSTFR
    format_tag: str = "standard"


class OutingRecord(BaseModel):
    """Confirmed cinema outing stored after explicit HITL approval."""

    outing_id: str
    user_id: str
    movies: list[OutingScreeningItem] = Field(..., min_length=1, max_length=2)
    origin_area: str
    travel_mode: TravelMode
    estimated_total_eur: float = Field(..., ge=0)
    pass_used: PassType | None = None
    notes: str = ""
    ics_download_path: str
    google_maps_url: str
    created_at: str
