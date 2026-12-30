"""Shared enums, strict tool input base class, and guided ToolError envelope."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictToolInput(BaseModel):
    """Base schema for all ADK tool inputs enforcing strict JSON validation."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ToolError(BaseModel):
    """Structured error envelope returning actionable recovery guidance to the LLM.

    Tools must return this model (never raise raw exceptions) so the agent can
    self-correct arguments, pick an alternative tool, or communicate constraints.
    """

    status: Literal["error"] = "error"
    error_code: str = Field(
        ...,
        description="Stable machine-readable error code (e.g. INVALID_ARRONDISSEMENT).",
    )
    message: str = Field(
        ...,
        description="Concise factual diagnosis of what failed.",
    )
    retryable: bool = Field(
        ...,
        description="Whether retrying with adjusted arguments or later may succeed.",
    )
    recovery_instruction: str = Field(
        ...,
        description="Actionable next step guiding the LLM how to recover cleanly.",
    )


class CinemaCategory(StrEnum):
    """Editorial classification of Parisian movie theatres."""

    CINEMATHEQUE = "cinematheque"
    ART_ET_ESSAI = "art_et_essai"
    INDEPENDENT = "independent"
    MULTIPLEX = "multiplex"


class PassType(StrEnum):
    """Major Parisian cinema fidelity cards and subscription passes."""

    UGC_ILLIMITE = "ugc_illimite"
    PATHE_CINEPASS = "pathe_cinepass"
    CARTE_CIP = "carte_cip"
    CINEMATHEQUE_LIBRE_PASS = "cinematheque_libre_pass"  # noqa: S105


class AudioVersion(StrEnum):
    """Screening audio/subtitle language preference."""

    VOSTFR = "VOSTFR"
    VF = "VF"
    ANY = "ANY"


class VostfrPolicy(StrEnum):
    """How consistently a Paris cinema screens foreign films in VOSTFR."""

    ALWAYS = "always"
    MOSTLY = "mostly"
    MIXED = "mixed"


class TimeWindow(StrEnum):
    """Broad screening time-of-day filters."""

    MORNING = "morning"
    AFTERNOON = "afternoon"
    EVENING = "evening"
    LATE = "late"
    ANY = "any"


class TravelMode(StrEnum):
    """Supported Paris transit modes for cinema routing."""

    TRANSIT = "transit"
    WALKING = "walking"
    BICYCLING = "bicycling"
    DRIVING = "driving"


class ConcessionType(StrEnum):
    """Ticket concession eligibility categories."""

    NONE = "none"
    STUDENT = "student"
    UNDER_26 = "under_26"
    SENIOR = "senior"


class EventCategory(StrEnum):
    """Types of special Parisian cinema events."""

    FESTIVAL = "festival"
    PREMIERE = "premiere"
    RETROSPECTIVE = "retrospective"
    ALL = "all"


class DataFreshness(StrEnum):
    """Provenance indicator so the agent transparently reports data freshness."""

    LIVE_API = "live_api"
    LIVE_WEB_SEARCH = "live_web_search"
    CURATED_CATALOG = "curated_catalog"
    DETERMINISTIC_FIXTURE = "deterministic_fixture"
