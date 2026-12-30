"""Movie History ADK tools backed by TMDB API, Wikipedia enrichment, and fixtures."""

from __future__ import annotations

from typing import Any

from pydantic import Field, ValidationError

from melies.config.secrets import SecretKey
from melies.config.settings import DataMode
from melies.data.catalog import normalize_text
from melies.schemas.cinema import (
    ActorFilmography,
    CinemaMovementInfo,
    DirectorFilmography,
    FilmSummary,
    MovieDetails,
)
from melies.schemas.common import DataFreshness, StrictToolInput
from melies.tools._clients import ExternalAPIError
from melies.tools._runtime import (
    api_tool_error,
    get_tool_runtime,
    make_tool_error,
    tool_contract,
    validation_tool_error,
)

# TMDB genre ID -> human-readable name mapping for live API responses.
_TMDB_GENRES: dict[int, str] = {
    12: "Adventure",
    14: "Fantasy",
    16: "Animation",
    18: "Drama",
    27: "Horror",
    28: "Action",
    35: "Comedy",
    36: "History",
    37: "Western",
    53: "Thriller",
    80: "Crime",
    99: "Documentary",
    878: "Science Fiction",
    9648: "Mystery",
    10402: "Music",
    10749: "Romance",
    10751: "Family",
    10752: "War",
}


class SearchDirectorFilmographyInput(StrictToolInput):
    """Input schema for `search_director_filmography`."""

    director_name: str = Field(..., min_length=2, max_length=120)
    decade: str | None = Field(default=None, pattern=r"^\d{4}s?$")
    max_results: int = Field(default=10, ge=1, le=25)


class SearchActorFilmographyInput(StrictToolInput):
    """Input schema for `search_actor_filmography`."""

    actor_name: str = Field(..., min_length=2, max_length=120)
    genre: str | None = Field(default=None, min_length=2, max_length=40)
    max_results: int = Field(default=10, ge=1, le=25)


class GetMovieDetailsInput(StrictToolInput):
    """Input schema for `get_movie_details`."""

    title: str = Field(..., min_length=1, max_length=200)
    release_year: int | None = Field(default=None, ge=1888, le=2035)


class ExploreCinemaMovementInput(StrictToolInput):
    """Input schema for `explore_cinema_movement_or_genre`."""

    topic: str = Field(..., min_length=2, max_length=120)
    country: str | None = Field(default=None, min_length=2, max_length=60)
    era: str | None = Field(default=None, min_length=2, max_length=60)


def _extract_year(release_date: str | None) -> int | None:
    if not release_date or len(release_date) < 4:
        return None
    prefix = release_date[:4]
    return int(prefix) if prefix.isdigit() else None


def _matches_decade(year: int | None, decade: str | None) -> bool:
    if not decade:
        return True
    if year is None:
        return False
    base = int(decade.rstrip("s"))
    start = (base // 10) * 10
    return start <= year <= start + 9


def _lookup_fixture_entry(mapping: dict[str, Any], query: str) -> dict[str, Any] | None:
    q_norm = normalize_text(query)
    for key, entry in mapping.items():
        k_norm = normalize_text(key)
        if q_norm == k_norm or q_norm in k_norm or k_norm in q_norm:
            return dict(entry)
    return None


@tool_contract(
    input_schema=SearchDirectorFilmographyInput,
    output_schema=DirectorFilmography,
)
async def search_director_filmography(
    director_name: str,
    decade: str | None = None,
    max_results: int = 10,
) -> dict[str, Any]:
    """Search a film director's biography and directed filmography.

    Queries the TMDB API in `live` or `hybrid` mode (when `TMDB_API_KEY` is configured)
    and uses Melies's deterministic cinema-history fixture catalog in `fixture` mode or
    as a fallback in `hybrid` mode.

    Args:
        director_name: Full or partial name of the film director (e.g. "Agnès Varda",
            "Jean-Luc Godard", "Federico Fellini"). Must be 2-120 characters.
        decade: Optional decade filter formatted as "1960s" or "1960" to restrict
            returned films to that 10-year window.
        max_results: Maximum number of films to return (between 1 and 25, default 10).

    Returns:
        A `DirectorFilmography` JSON dict containing `status="ok"`, `director`,
        `biography_snippet`, `films`, and `source` freshness metadata; or a `ToolError`
        dict with `recovery_instruction` if validation fails or the director is unknown.
    """
    try:
        args = SearchDirectorFilmographyInput(
            director_name=director_name,
            decade=decade,
            max_results=max_results,
        )
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint=(
                "Provide a valid director_name (2+ characters), optional decade like '1960s', "
                "and max_results between 1 and 25."
            ),
        )

    runtime = get_tool_runtime()
    mode = runtime.settings.data_mode
    has_tmdb_key = runtime.secret_provider.get_secret(SecretKey.TMDB_API_KEY) is not None

    if mode == DataMode.LIVE or (mode == DataMode.HYBRID and has_tmdb_key):
        try:
            search_res = await runtime.http_clients.tmdb_get(
                "search/person",
                params={"query": args.director_name, "include_adult": "false"},
            )
            results = search_res.get("results") or []
            if not results:
                return make_tool_error(
                    error_code="DIRECTOR_NOT_FOUND",
                    message=f"No director matching '{args.director_name}' was found on TMDB.",
                    retryable=True,
                    recovery_instruction=(
                        "Check the director's spelling (including French/Italian accents) or "
                        "try searching for one of their film titles with `get_movie_details`."
                    ),
                )
            person = results[0]
            person_id = int(person["id"])
            details = await runtime.http_clients.tmdb_get(f"person/{person_id}")
            credits = await runtime.http_clients.tmdb_get(f"person/{person_id}/movie_credits")

            directed = [
                item
                for item in (credits.get("crew") or [])
                if str(item.get("job", "")).lower() == "director"
            ]
            directed.sort(key=lambda m: float(m.get("popularity", 0.0)), reverse=True)

            films: list[FilmSummary] = []
            for movie in directed:
                year = _extract_year(movie.get("release_date"))
                if not _matches_decade(year, args.decade):
                    continue
                genre_names = [
                    _TMDB_GENRES[gid]
                    for gid in (movie.get("genre_ids") or [])
                    if gid in _TMDB_GENRES
                ]
                films.append(
                    FilmSummary(
                        tmdb_id=int(movie["id"]),
                        title=str(movie.get("title") or movie.get("original_title") or "Unknown"),
                        original_title=movie.get("original_title"),
                        release_year=year,
                        genres=genre_names,
                        director=str(details.get("name") or args.director_name),
                        overview_snippet=str(movie.get("overview") or "")[:200] or None,
                    )
                )
                if len(films) >= args.max_results:
                    break

            bio = str(details.get("biography") or "").strip()
            return DirectorFilmography(
                director=str(details.get("name") or args.director_name),
                biography_snippet=bio[:360] if bio else "Acclaimed film director.",
                films=films,
                source=DataFreshness.LIVE_API,
            ).model_dump(mode="json")
        except ExternalAPIError as exc:
            if mode == DataMode.LIVE:
                return api_tool_error(exc)

    # Deterministic fixture lookup (fixture mode or hybrid fallback)
    directors_map = runtime.catalog.fixture_tmdb.get("directors", {})
    entry = _lookup_fixture_entry(directors_map, args.director_name)
    if entry is None:
        known = ", ".join(str(v["director"]) for v in directors_map.values())
        return make_tool_error(
            error_code="DIRECTOR_NOT_FOUND",
            message=f"Director '{args.director_name}' was not found in the local cinema catalog.",
            retryable=True,
            recovery_instruction=(
                f"Check spelling or try a known fixture director ({known}); if TMDB_API_KEY "
                "is configured in hybrid/live mode, live TMDB lookup covers all directors."
            ),
        )

    films = [
        FilmSummary.model_validate(film)
        for film in entry.get("films", [])
        if _matches_decade(film.get("release_year"), args.decade)
    ][: args.max_results]
    return DirectorFilmography(
        director=str(entry["director"]),
        biography_snippet=str(entry["biography_snippet"]),
        films=films,
        source=DataFreshness.DETERMINISTIC_FIXTURE,
    ).model_dump(mode="json")


@tool_contract(
    input_schema=SearchActorFilmographyInput,
    output_schema=ActorFilmography,
)
async def search_actor_filmography(
    actor_name: str,
    genre: str | None = None,
    max_results: int = 10,
) -> dict[str, Any]:
    """Search a film actor's biography and notable filmography.

    Queries TMDB in `live`/`hybrid` mode (when `TMDB_API_KEY` is configured) and
    uses deterministic cinema fixtures in `fixture` mode or as hybrid fallback.

    Args:
        actor_name: Full or partial name of the actor (e.g. "Alain Delon",
            "Marcello Mastroianni", "Sandra Hüller"). Must be 2-120 characters.
        genre: Optional genre filter (e.g. "Thriller", "Crime", "Comedy", "Drama").
        max_results: Maximum number of films to return (between 1 and 25, default 10).

    Returns:
        An `ActorFilmography` JSON dict containing `status="ok"`, `actor`,
        `biography_snippet`, `films`, and `source`; or a guided `ToolError` dict.
    """
    try:
        args = SearchActorFilmographyInput(
            actor_name=actor_name,
            genre=genre,
            max_results=max_results,
        )
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint=(
                "Provide a valid actor_name (2+ characters), optional genre string, "
                "and max_results between 1 and 25."
            ),
        )

    runtime = get_tool_runtime()
    mode = runtime.settings.data_mode
    has_tmdb_key = runtime.secret_provider.get_secret(SecretKey.TMDB_API_KEY) is not None
    genre_norm = normalize_text(args.genre) if args.genre else None

    if mode == DataMode.LIVE or (mode == DataMode.HYBRID and has_tmdb_key):
        try:
            search_res = await runtime.http_clients.tmdb_get(
                "search/person",
                params={"query": args.actor_name, "include_adult": "false"},
            )
            results = search_res.get("results") or []
            if not results:
                return make_tool_error(
                    error_code="ACTOR_NOT_FOUND",
                    message=f"No actor matching '{args.actor_name}' was found on TMDB.",
                    retryable=True,
                    recovery_instruction="Verify actor name spelling and retry with full name.",
                )
            person_id = int(results[0]["id"])
            details = await runtime.http_clients.tmdb_get(f"person/{person_id}")
            credits = await runtime.http_clients.tmdb_get(f"person/{person_id}/movie_credits")

            cast_list = list(credits.get("cast") or [])
            cast_list.sort(key=lambda m: float(m.get("popularity", 0.0)), reverse=True)

            films: list[FilmSummary] = []
            for movie in cast_list:
                genre_names = [
                    _TMDB_GENRES[gid]
                    for gid in (movie.get("genre_ids") or [])
                    if gid in _TMDB_GENRES
                ]
                if genre_norm and not any(genre_norm in normalize_text(g) for g in genre_names):
                    continue
                films.append(
                    FilmSummary(
                        tmdb_id=int(movie["id"]),
                        title=str(movie.get("title") or movie.get("original_title") or "Unknown"),
                        original_title=movie.get("original_title"),
                        release_year=_extract_year(movie.get("release_date")),
                        genres=genre_names,
                        character=movie.get("character") or None,
                    )
                )
                if len(films) >= args.max_results:
                    break

            bio = str(details.get("biography") or "").strip()
            return ActorFilmography(
                actor=str(details.get("name") or args.actor_name),
                biography_snippet=bio[:360] if bio else "Notable screen performer.",
                films=films,
                source=DataFreshness.LIVE_API,
            ).model_dump(mode="json")
        except ExternalAPIError as exc:
            if mode == DataMode.LIVE:
                return api_tool_error(exc)

    actors_map = runtime.catalog.fixture_tmdb.get("actors", {})
    entry = _lookup_fixture_entry(actors_map, args.actor_name)
    if entry is None:
        known = ", ".join(str(v["actor"]) for v in actors_map.values())
        return make_tool_error(
            error_code="ACTOR_NOT_FOUND",
            message=f"Actor '{args.actor_name}' was not found in the local cinema catalog.",
            retryable=True,
            recovery_instruction=(
                f"Check spelling or try a known fixture actor ({known}), or search current "
                "Paris screenings directly with `find_paris_screenings`."
            ),
        )

    films = []
    for raw_film in entry.get("films", []):
        film = FilmSummary.model_validate(raw_film)
        if genre_norm and not any(genre_norm in normalize_text(g) for g in film.genres):
            continue
        films.append(film)
        if len(films) >= args.max_results:
            break

    return ActorFilmography(
        actor=str(entry["actor"]),
        biography_snippet=str(entry["biography_snippet"]),
        films=films,
        source=DataFreshness.DETERMINISTIC_FIXTURE,
    ).model_dump(mode="json")


@tool_contract(
    input_schema=GetMovieDetailsInput,
    output_schema=MovieDetails,
)
async def get_movie_details(
    title: str,
    release_year: int | None = None,
) -> dict[str, Any]:
    """Retrieve structured metadata for a specific movie (cast, director, runtime, synopsis).

    Queries TMDB in `live`/`hybrid` mode (when `TMDB_API_KEY` is configured) and
    uses deterministic fixtures in `fixture` mode or as hybrid fallback.

    Args:
        title: Movie title in French, English, or original language (e.g. "Cléo de 5 à 7",
            "À bout de souffle", "The Good, the Bad and the Ugly").
        release_year: Optional 4-digit release year (1888-2035) to disambiguate remakes.

    Returns:
        A `MovieDetails` JSON dict with `tmdb_id`, `title`, `original_title`, `directors`,
        `top_cast`, `runtime_minutes`, `genres`, `overview`, and `source`; or a guided
        `ToolError` dict if not found or invalid.
    """
    try:
        args = GetMovieDetailsInput(title=title, release_year=release_year)
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint="Provide a non-empty movie title and optional release_year (1888-2035).",
        )

    runtime = get_tool_runtime()
    mode = runtime.settings.data_mode
    has_tmdb_key = runtime.secret_provider.get_secret(SecretKey.TMDB_API_KEY) is not None

    if mode == DataMode.LIVE or (mode == DataMode.HYBRID and has_tmdb_key):
        try:
            params: dict[str, Any] = {"query": args.title, "include_adult": "false"}
            if args.release_year is not None:
                params["year"] = str(args.release_year)
            search_res = await runtime.http_clients.tmdb_get("search/movie", params=params)
            results = search_res.get("results") or []
            if not results:
                return make_tool_error(
                    error_code="MOVIE_NOT_FOUND",
                    message=f"No movie matching '{args.title}' was found on TMDB.",
                    retryable=True,
                    recovery_instruction=(
                        "Try searching with the original title or omit release_year "
                        "to widen results."
                    ),
                )
            movie_id = int(results[0]["id"])
            detail = await runtime.http_clients.tmdb_get(
                f"movie/{movie_id}",
                params={"append_to_response": "credits"},
            )
            credits = detail.get("credits") or {}
            directors = [
                str(c["name"])
                for c in (credits.get("crew") or [])
                if str(c.get("job", "")).lower() == "director"
            ]
            top_cast = [str(c["name"]) for c in (credits.get("cast") or [])[:6]]
            genres = [str(g["name"]) for g in (detail.get("genres") or [])]
            origin = [str(c) for c in (detail.get("origin_country") or [])]

            return MovieDetails(
                tmdb_id=movie_id,
                title=str(detail.get("title") or args.title),
                original_title=str(
                    detail.get("original_title") or detail.get("title") or args.title
                ),
                release_year=_extract_year(detail.get("release_date")),
                runtime_minutes=detail.get("runtime"),
                directors=directors,
                top_cast=top_cast,
                genres=genres,
                origin_countries=origin,
                original_language=detail.get("original_language"),
                overview=str(detail.get("overview") or ""),
                source=DataFreshness.LIVE_API,
            ).model_dump(mode="json")
        except ExternalAPIError as exc:
            if mode == DataMode.LIVE:
                return api_tool_error(exc)

    movies_map = runtime.catalog.fixture_tmdb.get("movies", {})
    entry = _lookup_fixture_entry(movies_map, args.title)
    if entry is None:
        return make_tool_error(
            error_code="MOVIE_NOT_FOUND",
            message=f"Movie '{args.title}' was not found in the local cinema catalog.",
            retryable=True,
            recovery_instruction=(
                "Try the original French/Italian/English title or call `find_paris_screenings` "
                "to check currently listed Paris screenings."
            ),
        )
    if args.release_year is not None and entry.get("release_year") != args.release_year:
        return make_tool_error(
            error_code="MOVIE_YEAR_MISMATCH",
            message=(
                f"Found '{entry['title']}' ({entry.get('release_year')}), which differs from "
                f"requested release_year={args.release_year}."
            ),
            retryable=True,
            recovery_instruction="Retry `get_movie_details` without `release_year` to inspect it.",
        )

    return MovieDetails.model_validate(
        {**entry, "source": DataFreshness.DETERMINISTIC_FIXTURE}
    ).model_dump(mode="json")


@tool_contract(
    input_schema=ExploreCinemaMovementInput,
    output_schema=CinemaMovementInfo,
)
async def explore_cinema_movement_or_genre(
    topic: str,
    country: str | None = None,
    era: str | None = None,
) -> dict[str, Any]:
    """Explain a cinema movement, national film wave, or genre with key directors and films.

    Covers movements such as *la Nouvelle Vague*, Italian Neorealism, Spaghetti Westerns,
    Italian cinema, and French Poetic Realism via Melies's curated index, enriched with
    Wikipedia REST summaries in `live`/`hybrid` mode when needed.

    Args:
        topic: Cinema movement, genre, or national tradition (e.g. "Nouvelle Vague",
            "spaghetti western", "Italian Neorealism", "French Poetic Realism").
        country: Optional country context (e.g. "France", "Italy", "Japan").
        era: Optional era context (e.g. "1960s", "post-war").

    Returns:
        A `CinemaMovementInfo` JSON dict listing `era`, `countries`, `summary`,
        `key_directors`, `essential_films`, and `source_attribution`; or a guided `ToolError`.
    """
    try:
        args = ExploreCinemaMovementInput(topic=topic, country=country, era=era)
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint="Provide a cinema movement or genre topic (at least 2 characters).",
        )

    runtime = get_tool_runtime()
    movements_map = runtime.catalog.fixture_tmdb.get("movements", {})
    entry = _lookup_fixture_entry(movements_map, args.topic)
    if entry is not None:
        return CinemaMovementInfo.model_validate(
            {**entry, "source": DataFreshness.CURATED_CATALOG}
        ).model_dump(mode="json")

    # Optional Wikipedia enrichment in live/hybrid mode for uncovered cinema topics
    if runtime.settings.data_mode in {DataMode.LIVE, DataMode.HYBRID}:
        try:
            wiki = await runtime.http_clients.wikipedia_summary(args.topic)
            extract = str(wiki.get("extract") or "").strip()
            if extract:
                return CinemaMovementInfo(
                    movement_name=str(wiki.get("title") or args.topic),
                    era=args.era or "Historical / Modern",
                    countries=[args.country] if args.country else ["International"],
                    summary=extract[:500],
                    key_directors=[],
                    essential_films=[],
                    source_attribution="Wikipedia REST Summary API",
                    source=DataFreshness.LIVE_API,
                ).model_dump(mode="json")
        except ExternalAPIError as exc:
            if runtime.settings.data_mode == DataMode.LIVE:
                return api_tool_error(exc)

    known_topics = ", ".join(str(v["movement_name"]) for v in movements_map.values())
    return make_tool_error(
        error_code="MOVEMENT_NOT_FOUND",
        message=f"No curated cinema movement entry matched '{args.topic}'.",
        retryable=True,
        recovery_instruction=(
            f"Try a related canonical movement ({known_topics}) or look up a representative "
            "director via `search_director_filmography`."
        ),
    )
