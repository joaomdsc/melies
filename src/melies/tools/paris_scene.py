"""Paris Scene ADK tools for current screenings, festivals, venues, and pass pricing."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from melies.data.catalog import normalize_text
from melies.schemas.cinema import (
    CinemaRecord,
    ParisCinemaEvent,
    ScreeningItem,
    TicketCostBreakdown,
)
from melies.schemas.common import (
    AudioVersion,
    ConcessionType,
    DataFreshness,
    EventCategory,
    PassType,
    StrictToolInput,
    TimeWindow,
)
from melies.tools._runtime import (
    get_tool_runtime,
    make_tool_error,
    tool_contract,
    validation_tool_error,
)


class FindParisScreeningsInput(StrictToolInput):
    """Input schema for `find_paris_screenings`."""

    movie_title: str | None = Field(default=None, min_length=1, max_length=150)
    director: str | None = Field(default=None, min_length=2, max_length=120)
    actor: str | None = Field(default=None, min_length=2, max_length=120)
    arrondissement: int | None = Field(default=None, ge=1, le=20)
    cinema_id: str | None = Field(default=None, min_length=2, max_length=80)
    version: AudioVersion = AudioVersion.ANY
    date_iso: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    time_window: TimeWindow = TimeWindow.ANY
    accepted_pass: PassType | None = None


class FindParisScreeningsOutput(BaseModel):
    """Output schema for `find_paris_screenings`."""

    status: Literal["ok"] = "ok"
    total_matches: int
    screenings: list[ScreeningItem]
    source_freshness: DataFreshness
    advisory_note: str | None = None


class ListFestivalsInput(StrictToolInput):
    """Input schema for `list_paris_festivals_and_premieres`."""

    date_from: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    category: EventCategory = EventCategory.ALL


class ListFestivalsOutput(BaseModel):
    """Output schema for `list_paris_festivals_and_premieres`."""

    status: Literal["ok"] = "ok"
    total_events: int
    events: list[ParisCinemaEvent]
    source_freshness: DataFreshness


class GetCinemaDetailsInput(StrictToolInput):
    """Input schema for `get_cinema_details_and_pricing`."""

    cinema_query: str = Field(..., min_length=2, max_length=120)


class GetCinemaDetailsOutput(BaseModel):
    """Output schema for `get_cinema_details_and_pricing`."""

    status: Literal["ok"] = "ok"
    cinema: CinemaRecord
    accepted_pass_summaries: list[str]
    source: DataFreshness = DataFreshness.CURATED_CATALOG


class CalculateTicketCostInput(StrictToolInput):
    """Input schema for `calculate_outing_ticket_cost`."""

    cinema_id: str = Field(..., min_length=2, max_length=80)
    user_passes: list[PassType] = Field(default_factory=list)
    party_size: int = Field(default=1, ge=1, le=12)
    time_slot: Literal["morning", "standard"] = "standard"
    format_tag: str = Field(default="standard", min_length=2, max_length=40)
    concession_type: ConcessionType = ConcessionType.NONE


def _matches_time_window(start_time: str, window: TimeWindow) -> bool:
    if window == TimeWindow.ANY:
        return True
    hour = int(start_time.split(":")[0])
    if window == TimeWindow.MORNING:
        return hour < 12
    if window == TimeWindow.AFTERNOON:
        return 12 <= hour < 18
    if window == TimeWindow.EVENING:
        return 18 <= hour < 21
    return hour >= 21


@tool_contract(
    input_schema=FindParisScreeningsInput,
    output_schema=FindParisScreeningsOutput,
)
async def find_paris_screenings(
    movie_title: str | None = None,
    director: str | None = None,
    actor: str | None = None,
    arrondissement: int | None = None,
    cinema_id: str | None = None,
    version: str = "ANY",
    date_iso: str | None = None,
    time_window: str = "any",
    accepted_pass: str | None = None,
) -> dict[str, Any]:
    """Search movies currently screening in Paris cinemas with multi-criteria filters.

    Filters Parisian screenings by film title, director, actor, arrondissement (1-20),
    specific cinema, audio/subtitle version (`VOSTFR`/`VF`/`ANY`), date, time of day,
    and accepted fidelity pass. In `hybrid`/`live` mode, combine with
    `search_live_paris_cinema_web` when up-to-the-minute showtimes are needed.

    Args:
        movie_title: Optional full or partial movie title (e.g. "Cléo de 5 à 7", "Dune").
        director: Optional director name (e.g. "Agnès Varda", "Jean-Luc Godard").
        actor: Optional actor name (e.g. "Alain Delon", "Sandra Hüller").
        arrondissement: Optional Paris arrondissement number between 1 and 20.
        cinema_id: Optional cinema ID or display name (e.g. "le-champo" or "Le Champo").
        version: Audio/subtitle preference: "VOSTFR", "VF", or "ANY" (default "ANY").
        date_iso: Optional screening date in YYYY-MM-DD format.
        time_window: Time-of-day filter: "morning", "afternoon", "evening", "late", or "any".
        accepted_pass: Optional fidelity pass filter ("ugc_illimite", "pathe_cinepass",
            "carte_cip", or "cinematheque_libre_pass").

    Returns:
        A `FindParisScreeningsOutput` JSON dict with matching `screenings`, `total_matches`,
        and `source_freshness`; or a guided `ToolError` dict if inputs are invalid.
    """
    try:
        args = FindParisScreeningsInput(
            movie_title=movie_title,
            director=director,
            actor=actor,
            arrondissement=arrondissement,
            cinema_id=cinema_id,
            version=AudioVersion(version.upper()) if isinstance(version, str) else version,
            date_iso=date_iso,
            time_window=TimeWindow(time_window.lower())
            if isinstance(time_window, str)
            else time_window,
            accepted_pass=PassType(accepted_pass.lower())
            if isinstance(accepted_pass, str)
            else accepted_pass,
        )
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            return validation_tool_error(
                exc,
                recovery_hint=(
                    "Ensure arrondissement is between 1 and 20, version is VOSTFR/VF/ANY, "
                    "time_window is morning/afternoon/evening/late/any, date_iso is YYYY-MM-DD, "
                    "and accepted_pass is one of ugc_illimite, pathe_cinepass, carte_cip, "
                    "or cinematheque_libre_pass."
                ),
            )
        return make_tool_error(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid enum value in screening filter: {exc}",
            retryable=True,
            recovery_instruction=(
                "Use valid enum values: version in {VOSTFR, VF, ANY}, time_window in "
                "{morning, afternoon, evening, late, any}, accepted_pass in "
                "{ugc_illimite, pathe_cinepass, carte_cip, cinematheque_libre_pass}."
            ),
        )

    runtime = get_tool_runtime()
    resolved_cinema_id: str | None = None
    if args.cinema_id:
        cinema = runtime.catalog.get_cinema(args.cinema_id)
        if cinema is None:
            suggestions = runtime.catalog.suggest_similar_cinemas(args.cinema_id)
            return make_tool_error(
                error_code="CINEMA_NOT_FOUND",
                message=f"No Paris cinema matched '{args.cinema_id}'.",
                retryable=True,
                recovery_instruction=(
                    f"Did you mean one of: {', '.join(suggestions)}? Call "
                    "`locate_paris_cinemas_by_area` to discover valid Paris cinema IDs."
                ),
            )
        resolved_cinema_id = cinema.cinema_id

    title_q = normalize_text(args.movie_title) if args.movie_title else None
    director_q = normalize_text(args.director) if args.director else None
    actor_q = normalize_text(args.actor) if args.actor else None

    matched: list[ScreeningItem] = []
    for item in runtime.catalog.fixture_screenings:
        if title_q and (
            title_q not in normalize_text(item.movie_title)
            and title_q not in normalize_text(item.original_title or "")
            and not any(title_q in normalize_text(g) for g in item.genres)
        ):
            continue
        if director_q and director_q not in normalize_text(item.director):
            continue
        if actor_q and not any(actor_q in normalize_text(a) for a in item.cast):
            continue
        if args.arrondissement is not None and item.arrondissement != args.arrondissement:
            continue
        if resolved_cinema_id is not None and item.cinema_id != resolved_cinema_id:
            continue
        if args.version != AudioVersion.ANY and item.version != args.version:
            continue
        if args.date_iso and item.date_iso != args.date_iso:
            continue
        if not _matches_time_window(item.start_time, args.time_window):
            continue
        if args.accepted_pass and args.accepted_pass not in item.accepted_passes:
            continue
        matched.append(item)

    matched.sort(key=lambda s: (s.date_iso, s.start_time, s.cinema_name))
    advisory: str | None = None
    if not matched:
        advisory = (
            "No screenings matched all filters in the local schedule. Consider relaxing "
            "arrondissement/time_window or calling `search_live_paris_cinema_web` in "
            "hybrid/live mode."
        )

    return FindParisScreeningsOutput(
        total_matches=len(matched),
        screenings=matched,
        source_freshness=DataFreshness.DETERMINISTIC_FIXTURE,
        advisory_note=advisory,
    ).model_dump(mode="json")


@tool_contract(
    input_schema=ListFestivalsInput,
    output_schema=ListFestivalsOutput,
)
async def list_paris_festivals_and_premieres(
    date_from: str | None = None,
    date_to: str | None = None,
    category: str = "all",
) -> dict[str, Any]:
    """List ongoing cinema festivals, Cinémathèque retrospectives, and avant-premières in Paris.

    Args:
        date_from: Optional inclusive start date filter in YYYY-MM-DD format.
        date_to: Optional inclusive end date filter in YYYY-MM-DD format.
        category: Event type filter: "festival", "premiere", "retrospective", or "all".

    Returns:
        A `ListFestivalsOutput` JSON dict listing matching Parisian cinema events, venues,
        highlight films, and pass eligibility; or a guided `ToolError` dict.
    """
    try:
        args = ListFestivalsInput(
            date_from=date_from,
            date_to=date_to,
            category=EventCategory(category.lower()) if isinstance(category, str) else category,
        )
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            return validation_tool_error(
                exc,
                recovery_hint=(
                    "Use YYYY-MM-DD dates and category in {festival, premiere, retrospective, all}."
                ),
            )
        return make_tool_error(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid event category: {category}",
            retryable=True,
            recovery_instruction="Choose category from: festival, premiere, retrospective, or all.",
        )

    runtime = get_tool_runtime()
    events: list[ParisCinemaEvent] = []
    for event in runtime.catalog.fixture_events:
        if args.category != EventCategory.ALL and event.category != args.category:
            continue
        if args.date_from and event.date_to < args.date_from:
            continue
        if args.date_to and event.date_from > args.date_to:
            continue
        events.append(event)

    return ListFestivalsOutput(
        total_events=len(events),
        events=events,
        source_freshness=DataFreshness.DETERMINISTIC_FIXTURE,
    ).model_dump(mode="json")


@tool_contract(
    input_schema=GetCinemaDetailsInput,
    output_schema=GetCinemaDetailsOutput,
)
async def get_cinema_details_and_pricing(cinema_query: str) -> dict[str, Any]:
    """Fetch complete details, metros, formats, accessibility, and pricing for a Paris cinema.

    Args:
        cinema_query: Cinema slug ID or display name (e.g. "le-champo", "Le Louxor",
            "La Cinémathèque française", "MK2 Bibliothèque").

    Returns:
        A `GetCinemaDetailsOutput` JSON dict with the full `CinemaRecord` and pass
        summaries; or a guided `ToolError` suggesting the closest Parisian cinemas.
    """
    try:
        args = GetCinemaDetailsInput(cinema_query=cinema_query)
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint="Provide a Paris cinema name or cinema_id of at least 2 characters.",
        )

    runtime = get_tool_runtime()
    cinema = runtime.catalog.get_cinema(args.cinema_query)
    if cinema is None:
        suggestions = runtime.catalog.suggest_similar_cinemas(args.cinema_query)
        return make_tool_error(
            error_code="CINEMA_NOT_FOUND",
            message=f"Could not find a Parisian cinema matching '{args.cinema_query}'.",
            retryable=True,
            recovery_instruction=(
                f"Try one of these closest Paris cinemas: {', '.join(suggestions)}, or search "
                "by arrondissement using `locate_paris_cinemas_by_area`."
            ),
        )

    pass_summaries = [
        f"{runtime.catalog.passes_by_type[p].display_name}: "
        f"{runtime.catalog.passes_by_type[p].notes}"
        for p in cinema.accepted_passes
        if p in runtime.catalog.passes_by_type
    ]
    return GetCinemaDetailsOutput(
        cinema=cinema,
        accepted_pass_summaries=pass_summaries,
    ).model_dump(mode="json")


@tool_contract(
    input_schema=CalculateTicketCostInput,
    output_schema=TicketCostBreakdown,
)
async def calculate_outing_ticket_cost(
    cinema_id: str,
    user_passes: list[str] | None = None,
    party_size: int = 1,
    time_slot: str = "standard",
    format_tag: str = "standard",
    concession_type: str = "none",
) -> dict[str, Any]:
    """Calculate optimal ticket cost and pass savings for a Paris cinema screening.

    Evaluates user fidelity cards (`UGC Illimité`, `Pathé CinéPass`, `Carte CIP`,
    `Cinémathèque Libre Pass`), morning (*matinée*) discounts, student/under-26/senior
    concessions, and premium format surcharges (70mm, IMAX, Dolby Cinema, 4DX).

    Args:
        cinema_id: Target Paris cinema ID or name (e.g. "le-champo", "pathe-wepler").
        user_passes: Optional list of user pass IDs ("ugc_illimite", "pathe_cinepass",
            "carte_cip", "cinematheque_libre_pass").
        party_size: Number of attendees (1-12, default 1). Monthly passes cover 1 seat;
            Carte CIP can cover the whole party.
        time_slot: Screening time tier: "morning" (before 12:00) or "standard".
        format_tag: Projection format (e.g. "standard", "35mm", "70mm", "IMAX", "Dolby Atmos").
        concession_type: Concession discount: "none", "student", "under_26", or "senior".

    Returns:
        A `TicketCostBreakdown` JSON dict with `recommended_pass_used`, `unit_price_eur`,
        `surcharge_eur`, `total_price_eur`, `savings_vs_standard_eur`, and `pricing_notes`;
        or a guided `ToolError` dict.
    """
    try:
        parsed_passes = [PassType(p.lower()) for p in (user_passes or [])]
        parsed_concession = ConcessionType(concession_type.lower())
        normalized_slot: Literal["morning", "standard"] = (
            "morning" if time_slot.lower() == "morning" else "standard"
        )
        if time_slot.lower() not in {"morning", "standard"}:
            return make_tool_error(
                error_code="INVALID_TIME_SLOT",
                message=f"Unsupported time_slot '{time_slot}'.",
                retryable=True,
                recovery_instruction="Set time_slot to either 'morning' or 'standard'.",
            )
        args = CalculateTicketCostInput(
            cinema_id=cinema_id,
            user_passes=parsed_passes,
            party_size=party_size,
            time_slot=normalized_slot,
            format_tag=format_tag,
            concession_type=parsed_concession,
        )
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            return validation_tool_error(
                exc,
                recovery_hint=(
                    "Ensure party_size is 1-12, user_passes uses valid pass IDs, and "
                    "concession_type is none/student/under_26/senior."
                ),
            )
        return make_tool_error(
            error_code="INVALID_PASS_OR_CONCESSION",
            message=f"Invalid pass or concession identifier: {exc}",
            retryable=True,
            recovery_instruction=(
                "Valid user_passes: ugc_illimite, pathe_cinepass, carte_cip, "
                "cinematheque_libre_pass. Valid concession_type: none, student, under_26, senior."
            ),
        )

    runtime = get_tool_runtime()
    cinema = runtime.catalog.get_cinema(args.cinema_id)
    if cinema is None:
        suggestions = runtime.catalog.suggest_similar_cinemas(args.cinema_id)
        return make_tool_error(
            error_code="CINEMA_NOT_FOUND",
            message=f"Cinema '{args.cinema_id}' was not found in the Paris catalog.",
            retryable=True,
            recovery_instruction=(
                f"Retry with a valid cinema_id. Closest matches: {', '.join(suggestions)}."
            ),
        )

    breakdown = runtime.catalog.calculate_ticket_cost(
        cinema,
        user_passes=args.user_passes,
        party_size=args.party_size,
        is_morning=(args.time_slot == "morning"),
        format_tag=args.format_tag,
        concession_type=args.concession_type,
    )
    return breakdown.model_dump(mode="json")
