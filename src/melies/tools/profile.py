"""User Profile & Memory ADK tools, including HITL ToolConfirmation gates."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from google.adk.tools import ToolContext
from pydantic import BaseModel, Field, ValidationError

from melies.schemas.common import AudioVersion, PassType, StrictToolInput
from melies.schemas.profile import MemoryNote, UserProfile
from melies.tools._runtime import (
    get_tool_runtime,
    make_tool_error,
    tool_contract,
    validation_tool_error,
)


class GetUserProfileInput(StrictToolInput):
    """Input schema for `get_user_cinema_profile`."""

    user_id: str = Field(default="default", min_length=1, max_length=64)


class GetUserProfileOutput(BaseModel):
    """Output schema for `get_user_cinema_profile`."""

    status: Literal["ok"] = "ok"
    profile: UserProfile
    recent_memories_count: int


class SearchMemoriesInput(StrictToolInput):
    """Input schema for `search_user_cinema_memories`."""

    query: str = Field(..., min_length=1, max_length=200)
    user_id: str = Field(default="default", min_length=1, max_length=64)
    limit: int = Field(default=5, ge=1, le=20)


class SearchMemoriesOutput(BaseModel):
    """Output schema for `search_user_cinema_memories`."""

    status: Literal["ok"] = "ok"
    query: str
    memories: list[MemoryNote]


class UpdateSensitiveProfileInput(StrictToolInput):
    """Input schema for HITL-protected `update_sensitive_user_profile`."""

    user_id: str = Field(default="default", min_length=1, max_length=64)
    home_arrondissement: int | None = Field(default=None, ge=1, le=20)
    home_metro: str | None = Field(default=None, min_length=2, max_length=80)
    fidelity_passes: list[PassType] | None = None
    preferred_version: AudioVersion | None = None
    pmr_required: bool | None = None


class UpdateSensitiveProfileOutput(BaseModel):
    """Output schema for `update_sensitive_user_profile`."""

    status: Literal["ok", "pending_confirmation", "rejected"]
    message: str
    updated_fields: list[str] = Field(default_factory=list)
    sanitized_profile: UserProfile | None = None


class ResetUserProfileInput(StrictToolInput):
    """Input schema for HITL-protected `reset_user_cinema_profile`."""

    user_id: str = Field(default="default", min_length=1, max_length=64)
    confirm_scope: Literal["preferences_only", "all_preferences_and_memories"] = "preferences_only"


class ResetUserProfileOutput(BaseModel):
    """Output schema for `reset_user_cinema_profile`."""

    status: Literal["ok", "pending_confirmation", "rejected"]
    message: str
    deleted_memories_count: int = 0


@tool_contract(
    input_schema=GetUserProfileInput,
    output_schema=GetUserProfileOutput,
)
async def get_user_cinema_profile(user_id: str = "default") -> dict[str, Any]:
    """Retrieve a user's persistent Parisian cinema preferences and active passes.

    Reads favorite directors, actors, genres, movements, preferred arrondissements,
    favorite cinemas, VOSTFR/VF preference, home area/metro, fidelity cards, and PMR
    accessibility requirements from persistent storage (SQLite locally, Firestore on Cloud Run).

    Args:
        user_id: Named profile identifier for the user (default "default").

    Returns:
        A `GetUserProfileOutput` JSON dict containing the user's `UserProfile` and count
        of stored episodic memories; or a guided `ToolError` dict on invalid input.
    """
    try:
        args = GetUserProfileInput(user_id=user_id)
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint="Pass a non-empty user_id string (1-64 characters).",
        )

    runtime = get_tool_runtime()
    storage = await runtime.ensure_storage()
    profile = await storage.get_user_profile(args.user_id) or UserProfile(user_id=args.user_id)
    memories = await storage.list_memory_notes(user_id=args.user_id, limit=20)
    return GetUserProfileOutput(
        profile=profile,
        recent_memories_count=len(memories),
    ).model_dump(mode="json")


@tool_contract(
    input_schema=SearchMemoriesInput,
    output_schema=SearchMemoriesOutput,
)
async def search_user_cinema_memories(
    query: str,
    user_id: str = "default",
    limit: int = 5,
) -> dict[str, Any]:
    """Search a user's sanitized episodic cinema memories by keyword (FTS5 / Firestore).

    Retrieves past cinema experiences, liked directors/cinemas, and preference notes
    relevant to the current request (e.g. "Nouvelle Vague", "Le Champo", "Italian").

    Args:
        query: Keywords describing the cinema topic, director, theatre, or mood to recall.
        user_id: Named profile identifier for the user (default "default").
        limit: Maximum number of memory notes to return (1-20, default 5).

    Returns:
        A `SearchMemoriesOutput` JSON dict with ranked sanitized `MemoryNote` records;
        or a guided `ToolError` dict if inputs are invalid.
    """
    try:
        args = SearchMemoriesInput(query=query, user_id=user_id, limit=limit)
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint="Provide a non-empty search query and limit between 1 and 20.",
        )

    runtime = get_tool_runtime()
    storage = await runtime.ensure_storage()
    memories = await storage.search_memory_notes(
        user_id=args.user_id,
        query=args.query,
        limit=args.limit,
    )
    return SearchMemoriesOutput(query=args.query, memories=memories).model_dump(mode="json")


@tool_contract(
    input_schema=UpdateSensitiveProfileInput,
    output_schema=UpdateSensitiveProfileOutput,
    requires_hitl=True,
)
async def update_sensitive_user_profile(
    tool_context: ToolContext,
    user_id: str = "default",
    home_arrondissement: int | None = None,
    home_metro: str | None = None,
    fidelity_passes: list[str] | None = None,
    preferred_version: str | None = None,
    pmr_required: bool | None = None,
) -> dict[str, Any]:
    """Update sensitive user profile settings behind an explicit HITL ToolConfirmation stop.

    Protects high-impact preference changes (home arrondissement/metro, active fidelity
    cards, audio/subtitle default, and PMR accessibility needs) by pausing via ADK's
    `tool_context.request_confirmation(...)` until the user explicitly approves.

    Args:
        user_id: Named profile identifier (default "default").
        home_arrondissement: Optional Parisian home/work arrondissement (1-20). Never
            pass an exact street address.
        home_metro: Optional nearest Paris metro station (e.g. "Bastille", "Odéon").
        fidelity_passes: Optional full replacement list of active fidelity passes
            ("ugc_illimite", "pathe_cinepass", "carte_cip", "cinematheque_libre_pass").
        preferred_version: Optional default language version ("VOSTFR", "VF", or "ANY").
        pmr_required: Optional boolean indicating wheelchair accessibility requirement.

    Returns:
        An `UpdateSensitiveProfileOutput` JSON dict with status `pending_confirmation`,
        `rejected`, or `ok` (with `updated_fields` and `sanitized_profile`); or a guided
        `ToolError` dict if arguments are invalid.
    """
    try:
        parsed_passes = (
            [PassType(p.lower()) for p in fidelity_passes] if fidelity_passes is not None else None
        )
        parsed_version = (
            AudioVersion(preferred_version.upper()) if preferred_version is not None else None
        )
        args = UpdateSensitiveProfileInput(
            user_id=user_id,
            home_arrondissement=home_arrondissement,
            home_metro=home_metro,
            fidelity_passes=parsed_passes,
            preferred_version=parsed_version,
            pmr_required=pmr_required,
        )
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            return validation_tool_error(
                exc,
                recovery_hint=(
                    "Ensure home_arrondissement is 1-20, fidelity_passes uses valid pass IDs, "
                    "and preferred_version is VOSTFR, VF, or ANY."
                ),
            )
        return make_tool_error(
            error_code="INVALID_PROFILE_VALUE",
            message=f"Invalid fidelity pass or audio version value: {exc}",
            retryable=True,
            recovery_instruction=(
                "Valid fidelity_passes: ugc_illimite, pathe_cinepass, carte_cip, "
                "cinematheque_libre_pass. Valid preferred_version: VOSTFR, VF, ANY."
            ),
        )

    runtime = get_tool_runtime()
    proposed_changes: dict[str, Any] = {}
    if args.home_arrondissement is not None:
        proposed_changes["home_arrondissement"] = args.home_arrondissement
    if args.home_metro is not None:
        proposed_changes["home_metro"] = runtime.redactor.redact_text(args.home_metro)
    if args.fidelity_passes is not None:
        proposed_changes["fidelity_passes"] = [p.value for p in args.fidelity_passes]
    if args.preferred_version is not None:
        proposed_changes["preferred_version"] = args.preferred_version.value
    if args.pmr_required is not None:
        proposed_changes["pmr_required"] = args.pmr_required

    if not proposed_changes:
        return make_tool_error(
            error_code="NO_PROFILE_CHANGES",
            message="No sensitive profile fields were supplied to update.",
            retryable=True,
            recovery_instruction=(
                "Specify at least one of home_arrondissement, home_metro, fidelity_passes, "
                "preferred_version, or pmr_required."
            ),
        )

    confirmation = tool_context.tool_confirmation
    if confirmation is None:
        summary_parts = [f"{k}={v}" for k, v in proposed_changes.items()]
        tool_context.request_confirmation(
            hint=(
                f"Confirm updating your saved cinema profile ({args.user_id}): "
                f"{', '.join(summary_parts)}?"
            ),
            payload={
                "action": "update_sensitive_user_profile",
                "user_id": args.user_id,
                "proposed_changes": proposed_changes,
            },
        )
        return UpdateSensitiveProfileOutput(
            status="pending_confirmation",
            message="Waiting for explicit user approval before modifying sensitive profile fields.",
            updated_fields=list(proposed_changes.keys()),
        ).model_dump(mode="json")

    if not confirmation.confirmed:
        return UpdateSensitiveProfileOutput(
            status="rejected",
            message="Profile update cancelled by the user. Existing settings remain unchanged.",
        ).model_dump(mode="json")

    storage = await runtime.ensure_storage()
    profile = await storage.get_user_profile(args.user_id) or UserProfile(user_id=args.user_id)
    if args.home_arrondissement is not None:
        profile.home_arrondissement = args.home_arrondissement
    if args.home_metro is not None:
        profile.home_metro = str(proposed_changes["home_metro"])
    if args.fidelity_passes is not None:
        profile.fidelity_passes = args.fidelity_passes
    if args.preferred_version is not None:
        profile.preferred_version = args.preferred_version
    if args.pmr_required is not None:
        profile.pmr_required = args.pmr_required
    profile.updated_at = datetime.now(tz=UTC).isoformat()

    await storage.save_user_profile(profile)
    return UpdateSensitiveProfileOutput(
        status="ok",
        message="Sensitive cinema profile settings updated after user confirmation.",
        updated_fields=list(proposed_changes.keys()),
        sanitized_profile=profile,
    ).model_dump(mode="json")


@tool_contract(
    input_schema=ResetUserProfileInput,
    output_schema=ResetUserProfileOutput,
    requires_hitl=True,
)
async def reset_user_cinema_profile(
    tool_context: ToolContext,
    confirm_scope: str = "preferences_only",
    user_id: str = "default",
) -> dict[str, Any]:
    """Reset a user's saved preferences (and optionally memories) behind a HITL confirmation gate.

    Destructive operation protected by ADK's `tool_context.request_confirmation(...)`
    so stored preferences and episodic notes are never wiped without explicit consent.

    Args:
        confirm_scope: Deletion scope — `"preferences_only"` resets structured preferences
            while keeping episodic notes; `"all_preferences_and_memories"` deletes both.
        user_id: Named profile identifier to reset (default "default").

    Returns:
        A `ResetUserProfileOutput` JSON dict reporting `pending_confirmation`, `rejected`,
        or `ok` along with `deleted_memories_count`; or a guided `ToolError` dict.
    """
    if confirm_scope not in {"preferences_only", "all_preferences_and_memories"}:
        return make_tool_error(
            error_code="INVALID_RESET_SCOPE",
            message=f"Unsupported confirm_scope '{confirm_scope}'.",
            retryable=True,
            recovery_instruction=(
                "Set confirm_scope to either 'preferences_only' or 'all_preferences_and_memories'."
            ),
        )
    scope_literal: Literal["preferences_only", "all_preferences_and_memories"] = (
        "all_preferences_and_memories"
        if confirm_scope == "all_preferences_and_memories"
        else "preferences_only"
    )
    try:
        args = ResetUserProfileInput(user_id=user_id, confirm_scope=scope_literal)
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint="Provide a valid user_id and confirm_scope.",
        )

    confirmation = tool_context.tool_confirmation
    if confirmation is None:
        scope_desc = (
            "all saved cinema preferences AND episodic memory notes"
            if args.confirm_scope == "all_preferences_and_memories"
            else "your saved cinema preferences (keeping episodic memory notes)"
        )
        tool_context.request_confirmation(
            hint=f"Are you sure you want to permanently reset {scope_desc} for '{args.user_id}'?",
            payload={
                "action": "reset_user_cinema_profile",
                "user_id": args.user_id,
                "confirm_scope": args.confirm_scope,
            },
        )
        return ResetUserProfileOutput(
            status="pending_confirmation",
            message="Waiting for explicit user confirmation before resetting profile data.",
        ).model_dump(mode="json")

    if not confirmation.confirmed:
        return ResetUserProfileOutput(
            status="rejected",
            message=(
                "Profile reset cancelled by user. All saved preferences and memories remain intact."
            ),
        ).model_dump(mode="json")

    runtime = get_tool_runtime()
    storage = await runtime.ensure_storage()
    await storage.save_user_profile(UserProfile(user_id=args.user_id))
    deleted_count = 0
    if args.confirm_scope == "all_preferences_and_memories":
        deleted_count = await storage.delete_user_memories(args.user_id)

    return ResetUserProfileOutput(
        status="ok",
        message=f"Reset cinema profile for '{args.user_id}' (scope={args.confirm_scope}).",
        deleted_memories_count=deleted_count,
    ).model_dump(mode="json")
