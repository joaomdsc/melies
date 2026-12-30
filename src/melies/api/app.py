"""FastAPI application factory with lifespan management, Web UI assets & OTel tracing."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from melies import __version__
from melies.api.rate_limit import SlidingWindowRateLimiter
from melies.api.routes import build_router
from melies.api.runtime import MeliesChatRuntime
from melies.config.settings import MeliesSettings, get_settings
from melies.observability.logging import configure_logging
from melies.observability.tracing import (
    configure_tracing,
    instrument_fastapi_app,
    instrument_httpx,
)

_WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def create_app(
    settings: MeliesSettings | None = None,
    *,
    runtime: MeliesChatRuntime | None = None,
) -> FastAPI:
    """Create and configure the unified Melies FastAPI application."""
    active_settings = settings or get_settings()
    configure_tracing(active_settings)
    configure_logging(active_settings)

    chat_runtime = runtime or MeliesChatRuntime(active_settings)
    rate_limiter = SlidingWindowRateLimiter(
        max_requests_per_minute=active_settings.rate_limit_rpm,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
        await chat_runtime.start()
        try:
            yield
        finally:
            await chat_runtime.shutdown()

    app = FastAPI(
        title="Melies — Paris Cinema Concierge",
        version=__version__,
        description=(
            "Multi-agent Parisian cinema concierge built with Google ADK, Gemini, "
            "Google Maps Platform, and TMDB."
        ),
        lifespan=_lifespan,
    )
    app.state.melies_runtime = chat_runtime
    app.state.melies_settings = active_settings

    app.include_router(build_router(runtime=chat_runtime, rate_limiter=rate_limiter))

    if _WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_WEB_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            return FileResponse(_WEB_DIR / "index.html")

    instrument_httpx()
    instrument_fastapi_app(app)
    return app
