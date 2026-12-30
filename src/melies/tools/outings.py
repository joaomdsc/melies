"""HITL cinema outing finalization tool and RFC-5545 `.ics` calendar invite builder."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote_plus

from google.adk.tools import ToolContext
from pydantic import BaseModel, Field, ValidationError

from melies.schemas.cinema import OutingRecord, OutingScreeningItem
from melies.schemas.common import PassType, StrictToolInput, TravelMode
from melies.tools._runtime import (
    get_tool_runtime,
    make_tool_error,
    tool_contract,
    validation_tool_error,
)


class ProposeOutingInput(StrictToolInput):
    """Input schema for HITL-protected `propose_and_finalize_cinema_outing`."""

    user_id: str = Field(default="default", min_length=1, max_length=64)
    movies: list[OutingScreeningItem] = Field(..., min_length=1, max_length=2)
    origin_area: str = Field(..., min_length=2, max_length=120)
    travel_mode: TravelMode = TravelMode.TRANSIT
    estimated_total_eur: float = Field(..., ge=0.0, le=500.0)
    pass_used: PassType | None = None
    notes: str = Field(default="", max_length=400)


class ProposeOutingOutput(BaseModel):
    """Output schema for `propose_and_finalize_cinema_outing`."""

    status: Literal["confirmed", "pending_confirmation", "rejected"]
    message: str
    outing_id: str | None = None
    ics_download_path: str | None = None
    google_maps_url: str | None = None
    summary: str = ""


def _ics_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _format_ics_local_dt(date_iso: str, hhmm: str) -> str:
    compact_date = date_iso.replace("-", "")
    compact_time = hhmm.replace(":", "")
    return f"{compact_date}T{compact_time}00"


def build_outing_ics(
    outing: OutingRecord,
    *,
    cinema_addresses: dict[str, str] | None = None,
) -> str:
    """Generate an RFC-5545 `.ics` calendar file for a 1- or 2-movie Parisian cinema outing."""
    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Melies Paris Cinema Concierge//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    addresses = cinema_addresses or {}

    for idx, screening in enumerate(outing.movies, start=1):
        location = addresses.get(
            screening.cinema_id,
            f"{screening.cinema_name}, {screening.arrondissement}e arrondissement, Paris",
        )
        desc_parts = [
            f"Cinema: {screening.cinema_name} ({screening.arrondissement}e)",
            f"Version/Format: {screening.version.value} / {screening.format_tag}",
            f"Estimated total outing cost: {outing.estimated_total_eur:.2f} EUR",
        ]
        if outing.pass_used:
            desc_parts.append(f"Pass used: {outing.pass_used.value}")
        if outing.notes:
            desc_parts.append(f"Notes: {outing.notes}")
        desc_parts.append(f"Directions: {outing.google_maps_url}")

        dt_start = _format_ics_local_dt(screening.date_iso, screening.start_time)
        dt_end = _format_ics_local_dt(screening.date_iso, screening.end_time)
        summary_text = _ics_escape(f"Cinema: {screening.movie_title} ({screening.version.value})")

        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{outing.outing_id}-{idx}@melies.paris",
                f"DTSTAMP:{stamp}",
                f"DTSTART;TZID=Europe/Paris:{dt_start}",
                f"DTEND;TZID=Europe/Paris:{dt_end}",
                f"SUMMARY:{summary_text}",
                f"LOCATION:{_ics_escape(location)}",
                f"DESCRIPTION:{_ics_escape(' | '.join(desc_parts))}",
                "END:VEVENT",
            ]
        )

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


@tool_contract(
    input_schema=ProposeOutingInput,
    output_schema=ProposeOutingOutput,
    requires_hitl=True,
)
async def propose_and_finalize_cinema_outing(
    tool_context: ToolContext,
    movies: list[dict[str, Any]],
    origin_area: str,
    travel_mode: str = "transit",
    estimated_total_eur: float = 0.0,
    pass_used: str | None = None,
    notes: str = "",
    user_id: str = "default",
) -> dict[str, Any]:
    """Finalize a planned Paris cinema outing and generate an `.ics` invite after HITL approval.

    Pauses via ADK's `tool_context.request_confirmation(...)` with a full itinerary and
    ticket-cost summary before persisting the outing record or generating the downloadable
    `.ics` calendar invite. Supports both single-movie outings and double features (1-2 films).

    Args:
        movies: List of 1-2 screening dicts, each containing `movie_title`, `cinema_id`,
            `cinema_name`, `arrondissement` (1-20), `date_iso` (YYYY-MM-DD), `start_time`
            (HH:MM), `end_time` (HH:MM), optional `version` ("VOSTFR"/"VF"), and `format_tag`.
        origin_area: PII-safe Parisian starting area or metro station (e.g. "Odéon", "11e").
        travel_mode: Transport mode: "transit", "walking", "bicycling", or "driving".
        estimated_total_eur: Total estimated ticket cost in EUR (0.0-500.0).
        pass_used: Optional fidelity pass applied ("ugc_illimite", "pathe_cinepass",
            "carte_cip", or "cinematheque_libre_pass").
        notes: Optional short itinerary notes (scrubbed for PII before persistence).
        user_id: Named user profile identifier (default "default").

    Returns:
        A `ProposeOutingOutput` JSON dict with status `pending_confirmation`, `rejected`,
        or `confirmed` (including `outing_id`, `ics_download_path`, and `google_maps_url`);
        or a guided `ToolError` dict if validation fails.
    """
    try:
        parsed_movies = [OutingScreeningItem.model_validate(item) for item in movies]
        parsed_mode = TravelMode(travel_mode.lower())
        parsed_pass = PassType(pass_used.lower()) if pass_used else None
        args = ProposeOutingInput(
            user_id=user_id,
            movies=parsed_movies,
            origin_area=origin_area,
            travel_mode=parsed_mode,
            estimated_total_eur=estimated_total_eur,
            pass_used=parsed_pass,
            notes=notes,
        )
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            return validation_tool_error(
                exc,
                recovery_hint=(
                    "Provide 1-2 valid screening dicts with movie_title, cinema_id, cinema_name, "
                    "arrondissement (1-20), date_iso (YYYY-MM-DD), start_time/end_time (HH:MM), "
                    "and non-negative estimated_total_eur."
                ),
            )
        return make_tool_error(
            error_code="INVALID_OUTING_ARGUMENT",
            message=f"Invalid travel_mode or pass_used value: {exc}",
            retryable=True,
            recovery_instruction=(
                "Use travel_mode in {transit, walking, bicycling, driving} and pass_used in "
                "{ugc_illimite, pathe_cinepass, carte_cip, cinematheque_libre_pass}."
            ),
        )

    runtime = get_tool_runtime()
    safe_origin = runtime.redactor.redact_text(args.origin_area)
    safe_notes = runtime.redactor.redact_text(args.notes)

    first_movie = args.movies[0]
    first_cinema = runtime.catalog.get_cinema(first_movie.cinema_id)
    dest_param = (
        f"{first_cinema.latitude:.6f},{first_cinema.longitude:.6f}"
        if first_cinema
        else quote_plus(f"{first_movie.cinema_name}, Paris, France")
    )
    maps_url = (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={quote_plus(f'{safe_origin}, Paris, France')}"
        f"&destination={dest_param}"
        f"&travelmode={args.travel_mode.value}"
    )

    films_desc = " + ".join(
        f"{m.movie_title} at {m.cinema_name} ({m.date_iso} {m.start_time})" for m in args.movies
    )
    pass_text = f" using {args.pass_used.value}" if args.pass_used else ""
    summary = (
        f"{films_desc} | Origin: {safe_origin} ({args.travel_mode.value}) | "
        f"Estimated cost: {args.estimated_total_eur:.2f} EUR{pass_text}"
    )

    confirmation = tool_context.tool_confirmation
    if confirmation is None:
        tool_context.request_confirmation(
            hint=(
                "Confirm finalizing this Paris cinema outing and generating your .ics invite?\n"
                f"{summary}"
            ),
            payload={
                "action": "propose_and_finalize_cinema_outing",
                "user_id": args.user_id,
                "movies": [m.model_dump(mode="json") for m in args.movies],
                "origin_area": safe_origin,
                "travel_mode": args.travel_mode.value,
                "estimated_total_eur": args.estimated_total_eur,
                "pass_used": args.pass_used.value if args.pass_used else None,
                "summary": summary,
            },
        )
        return ProposeOutingOutput(
            status="pending_confirmation",
            message="Waiting for explicit user approval to finalize outing and create .ics invite.",
            summary=summary,
        ).model_dump(mode="json")

    if not confirmation.confirmed:
        return ProposeOutingOutput(
            status="rejected",
            message=(
                "Outing finalization cancelled by user. No outing or calendar invite was saved."
            ),
            summary=summary,
        ).model_dump(mode="json")

    outing_id = f"out-{uuid.uuid4().hex[:10]}"
    ics_path = f"/api/v1/outings/{outing_id}.ics"
    record = OutingRecord(
        outing_id=outing_id,
        user_id=args.user_id,
        movies=args.movies,
        origin_area=safe_origin,
        travel_mode=args.travel_mode,
        estimated_total_eur=round(args.estimated_total_eur, 2),
        pass_used=args.pass_used,
        notes=safe_notes,
        ics_download_path=ics_path,
        google_maps_url=maps_url,
        created_at=datetime.now(tz=UTC).isoformat(),
    )

    cinema_addresses: dict[str, str] = {}
    for m in args.movies:
        c = runtime.catalog.get_cinema(m.cinema_id)
        if c is not None:
            cinema_addresses[m.cinema_id] = f"{c.name}, {c.public_address}"

    ics_content = build_outing_ics(record, cinema_addresses=cinema_addresses)
    storage = await runtime.ensure_storage()
    await storage.save_outing(record, ics_content)

    result = ProposeOutingOutput(
        status="confirmed",
        message="Cinema outing finalized and .ics calendar invite generated.",
        outing_id=outing_id,
        ics_download_path=ics_path,
        google_maps_url=maps_url,
        summary=summary,
    ).model_dump(mode="json")

    tool_context.state["temp:latest_outing"] = result
    return result
