"""Integration tests for Textual + Rich MeliesTUI (Pilot) and HTTP/SSE TUI client."""

from __future__ import annotations

import httpx
from textual.widgets import Input

from melies.api import create_app
from melies.config.settings import MeliesSettings
from melies.tui import ConfirmationModal, HttpMeliesClient, LocalMeliesClient, MeliesTUI


async def test_textual_tui_chat_and_hitl_modal_approve_and_reject(
    fixture_settings: MeliesSettings,
) -> None:
    local_client = LocalMeliesClient(fixture_settings)
    tui = MeliesTUI(client=local_client, user_id="camille")

    async with tui.run_test(size=(100, 34)) as pilot:
        # 1. Standard cinema query displays assistant reply
        input_widget = tui.query_one("#chat-input", Input)
        input_widget.value = "Which Agnès Varda films are playing in Paris?"
        await pilot.press("enter")
        await tui.workers.wait_for_complete()
        await pilot.pause()

        assert tui.session_id is not None
        entries = list(tui.query(".chat-entry"))
        assert len(entries) >= 3  # welcome + user + assistant

        # 2. HITL Outing finalization pushes ConfirmationModal -> press 'y' to Approve
        input_widget.value = "Finalize tonight's screening at Le Champo and create calendar invite"
        await pilot.press("enter")
        await tui.workers.wait_for_complete()
        await pilot.pause()

        assert isinstance(tui.screen, ConfirmationModal)
        await pilot.press("y")
        await tui.workers.wait_for_complete()
        await pilot.pause()

        assert not isinstance(tui.screen, ConfirmationModal)
        outings = await local_client._runtime.tool_runtime.storage.list_outings(user_id="camille")
        assert len(outings) == 1

        # 3. HITL Profile reset pushes ConfirmationModal -> press 'n' to Reject
        input_widget.value = "Delete all my saved preferences and memories"
        await pilot.press("enter")
        await tui.workers.wait_for_complete()
        await pilot.pause()

        assert isinstance(tui.screen, ConfirmationModal)
        await pilot.press("n")
        await tui.workers.wait_for_complete()
        await pilot.pause()

        assert not isinstance(tui.screen, ConfirmationModal)


async def test_http_melies_client_streams_sse_from_fastapi(
    fixture_settings: MeliesSettings,
) -> None:
    app = create_app(fixture_settings)
    transport = httpx.ASGITransport(app=app)
    async_http = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    client = HttpMeliesClient(base_url="http://testserver", http_client=async_http)

    try:
        events = [
            env
            async for env in client.stream_chat(
                user_id="camille",
                message="Je cherche une séance VOSTFR au Champo ce soir",
            )
        ]
        names = [e.event for e in events]
        assert "session_init" in names
        assert "map_update" in names
        assert "token" in names
        assert names[-1] == "done"
    finally:
        await async_http.aclose()
        await app.state.melies_runtime.shutdown()
