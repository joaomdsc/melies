"""Streamlined Textual + Rich chatbot TUI with keyboard-accessible HITL confirmation modal."""

from __future__ import annotations

import json
from typing import Any, ClassVar

from rich.markdown import Markdown
from rich.panel import Panel
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Footer, Header, Input, Static

from melies.schemas.api import SSEEventEnvelope
from melies.tui.client import TUIBackendClient


class ConfirmationModal(ModalScreen[bool]):
    """Keyboard-accessible modal for approving or rejecting HITL ToolConfirmation stops."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "approve", "Approve"),
        Binding("n", "reject", "Reject"),
        Binding("escape", "reject", "Reject"),
    ]

    DEFAULT_CSS = """
    ConfirmationModal {
        align: center middle;
    }
    #hitl-dialog {
        width: 72;
        max-height: 80%;
        border: thick $warning;
        background: $surface;
        padding: 1 2;
    }
    #hitl-title {
        text-style: bold;
        color: $warning;
        margin-bottom: 1;
    }
    #hitl-payload {
        border: solid $panel;
        padding: 1;
        margin: 1 0;
        max-height: 14;
        overflow-y: auto;
    }
    #hitl-buttons {
        height: auto;
        align-horizontal: right;
        margin-top: 1;
    }
    #hitl-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, *, hint: str, payload: dict[str, Any]) -> None:
        super().__init__()
        self._hint = hint
        self._payload = payload

    def compose(self) -> ComposeResult:
        with Vertical(id="hitl-dialog"):
            yield Static("Confirmation Required (HITL)", id="hitl-title")
            yield Static(self._hint, id="hitl-hint")
            yield Static(json.dumps(self._payload, indent=2), id="hitl-payload")
            with Horizontal(id="hitl-buttons"):
                yield Button("Reject (n)", id="btn-reject", variant="default")
                yield Button("Approve (y)", id="btn-approve", variant="success")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "btn-approve")

    def action_approve(self) -> None:
        self.dismiss(True)

    def action_reject(self) -> None:
        self.dismiss(False)


class MeliesTUI(App[None]):
    """Streamlined Textual + Rich chatbot TUI for planning Paris cinema outings."""

    TITLE = "Méliès — Paris Cinema Concierge"

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+l", "new_session", "New Session"),
        Binding("ctrl+c", "quit", "Quit"),
    ]

    CSS = """
    #chat-scroll {
        height: 1fr;
        padding: 1 2;
    }
    .chat-entry {
        margin-bottom: 1;
    }
    #chat-input {
        dock: bottom;
        margin: 0 2 1 2;
    }
    """

    def __init__(self, *, client: TUIBackendClient, user_id: str = "default") -> None:
        super().__init__()
        self._client = client
        self._user_id = user_id
        self.session_id: str | None = None
        self.sub_title = f"profile={user_id} | {client.target_label}"

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        yield VerticalScroll(id="chat-scroll")
        yield Input(
            placeholder="Ask Méliès in EN or FR about Paris screenings, passes, or directions...",
            id="chat-input",
        )
        yield Footer()

    def on_mount(self) -> None:
        self._append_panel(
            role="Méliès",
            markdown_text=(
                "Bonjour ! Ask me about Paris screenings, directors, *Art et Essai* cinemas, "
                "fidelity passes, or transit directions."
            ),
            border_style="gold3",
        )
        self.query_one("#chat-input", Input).focus()

    async def on_unmount(self) -> None:
        await self._client.close()

    def _append_panel(self, *, role: str, markdown_text: str, border_style: str) -> Static:
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        widget = Static(
            Panel(Markdown(markdown_text), title=role, border_style=border_style),
            classes="chat-entry",
        )
        scroll.mount(widget)
        scroll.scroll_end(animate=False)
        return widget

    def action_new_session(self) -> None:
        self.session_id = None
        self._append_panel(
            role="System",
            markdown_text="Started a new Paris cinema session.",
            border_style="dim",
        )

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        event.input.value = ""
        self._append_panel(role=self._user_id, markdown_text=text, border_style="cyan")
        self.run_worker(self._handle_chat_turn(text), exclusive=True)

    async def _handle_chat_turn(self, message: str) -> None:
        try:
            await self._consume_events(
                self._client.stream_chat(
                    user_id=self._user_id,
                    message=message,
                    session_id=self.session_id,
                )
            )
        except Exception as exc:
            self._append_panel(
                role="Error",
                markdown_text=f"Connection or runtime error: `{exc}`",
                border_style="red",
            )

    async def _handle_confirm(self, confirmation_id: str, approved: bool) -> None:
        if not self.session_id:
            return
        try:
            await self._consume_events(
                self._client.stream_confirm(
                    user_id=self._user_id,
                    session_id=self.session_id,
                    confirmation_id=confirmation_id,
                    approved=approved,
                )
            )
        except Exception as exc:
            self._append_panel(
                role="Error",
                markdown_text=f"Confirmation error: `{exc}`",
                border_style="red",
            )

    async def _consume_events(self, stream: Any) -> None:
        buffer_parts: list[str] = []
        pending_conf: dict[str, Any] | None = None
        outing_info: dict[str, Any] | None = None

        async for env in stream:
            assert isinstance(env, SSEEventEnvelope)  # noqa: S101
            if env.event == "session_init" and env.data.get("session_id"):
                self.session_id = str(env.data["session_id"])
            elif env.event == "token" and env.data.get("text"):
                buffer_parts.append(str(env.data["text"]))
            elif env.event == "confirmation_required":
                pending_conf = env.data
            elif env.event == "outing_created":
                outing_info = env.data
            elif env.event == "error":
                buffer_parts.append(f"\n\n**Error:** {env.data.get('message', 'Request failed.')}")

        full_text = "".join(buffer_parts).strip()
        if outing_info and outing_info.get("ics_download_path"):
            full_text = (
                f"{full_text}\n\nCalendar invite: `{outing_info['ics_download_path']}`"
            ).strip()

        if full_text:
            self._append_panel(role="Méliès", markdown_text=full_text, border_style="gold3")

        if pending_conf is not None:
            conf_id = str(pending_conf["confirmation_id"])
            hint = str(pending_conf.get("hint") or "Confirm this action?")
            payload = dict(pending_conf.get("payload") or {})

            def _on_modal_closed(approved: bool | None) -> None:
                self.run_worker(
                    self._handle_confirm(conf_id, bool(approved)),
                    exclusive=True,
                )

            self.push_screen(ConfirmationModal(hint=hint, payload=payload), _on_modal_closed)
