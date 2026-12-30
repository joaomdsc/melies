"""Native ADK FunctionTools for Melies with strict Pydantic v2 schemas & guided errors."""

from collections.abc import Callable
from typing import Any

from melies.tools._clients import (
    ALLOWED_EXTERNAL_DOMAINS,
    ExternalAPIClients,
    ExternalAPIError,
    is_url_allowed,
)
from melies.tools._runtime import (
    ToolRuntime,
    create_tool_runtime,
    get_tool_runtime,
    reset_tool_runtime,
    set_tool_runtime,
)
from melies.tools.geography import (
    calculate_route_to_cinema,
    generate_cinema_map_payload,
    locate_paris_cinemas_by_area,
)
from melies.tools.movie_history import (
    explore_cinema_movement_or_genre,
    get_movie_details,
    search_actor_filmography,
    search_director_filmography,
)
from melies.tools.outings import build_outing_ics, propose_and_finalize_cinema_outing
from melies.tools.paris_scene import (
    calculate_outing_ticket_cost,
    find_paris_screenings,
    get_cinema_details_and_pricing,
    list_paris_festivals_and_premieres,
)
from melies.tools.profile import (
    get_user_cinema_profile,
    reset_user_cinema_profile,
    search_user_cinema_memories,
    update_sensitive_user_profile,
)

MOVIE_HISTORY_TOOLS: tuple[Callable[..., Any], ...] = (
    search_director_filmography,
    search_actor_filmography,
    get_movie_details,
    explore_cinema_movement_or_genre,
)

PARIS_SCENE_TOOLS: tuple[Callable[..., Any], ...] = (
    find_paris_screenings,
    list_paris_festivals_and_premieres,
    get_cinema_details_and_pricing,
    calculate_outing_ticket_cost,
)

GEOGRAPHY_TOOLS: tuple[Callable[..., Any], ...] = (
    locate_paris_cinemas_by_area,
    calculate_route_to_cinema,
    generate_cinema_map_payload,
)

PROFILE_AND_OUTING_TOOLS: tuple[Callable[..., Any], ...] = (
    get_user_cinema_profile,
    search_user_cinema_memories,
    update_sensitive_user_profile,
    reset_user_cinema_profile,
    propose_and_finalize_cinema_outing,
)

ALL_DOMAIN_TOOL_FUNCTIONS: tuple[Callable[..., Any], ...] = (
    *MOVIE_HISTORY_TOOLS,
    *PARIS_SCENE_TOOLS,
    *GEOGRAPHY_TOOLS,
    *PROFILE_AND_OUTING_TOOLS,
)

__all__ = [
    "ALLOWED_EXTERNAL_DOMAINS",
    "ALL_DOMAIN_TOOL_FUNCTIONS",
    "GEOGRAPHY_TOOLS",
    "MOVIE_HISTORY_TOOLS",
    "PARIS_SCENE_TOOLS",
    "PROFILE_AND_OUTING_TOOLS",
    "ExternalAPIClients",
    "ExternalAPIError",
    "ToolRuntime",
    "build_outing_ics",
    "calculate_outing_ticket_cost",
    "calculate_route_to_cinema",
    "create_tool_runtime",
    "explore_cinema_movement_or_genre",
    "find_paris_screenings",
    "generate_cinema_map_payload",
    "get_cinema_details_and_pricing",
    "get_movie_details",
    "get_tool_runtime",
    "get_user_cinema_profile",
    "is_url_allowed",
    "list_paris_festivals_and_premieres",
    "locate_paris_cinemas_by_area",
    "propose_and_finalize_cinema_outing",
    "reset_tool_runtime",
    "reset_user_cinema_profile",
    "search_actor_filmography",
    "search_director_filmography",
    "search_user_cinema_memories",
    "set_tool_runtime",
    "update_sensitive_user_profile",
]
