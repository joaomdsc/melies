"""Structured JSON logging with mandatory PII scrubbing and OTel trace correlation."""

from __future__ import annotations

import logging
import sys
from typing import Any, TextIO

import structlog
from structlog.types import EventDict, Processor, WrappedLogger

from melies import __version__
from melies.config.settings import MeliesSettings
from melies.observability.tracing import get_current_trace_ids
from melies.privacy.redactor import PIIRedactor, default_redactor, hash_user_id


def _make_service_metadata_processor(settings: MeliesSettings) -> Processor:
    def _processor(
        _logger: WrappedLogger,
        _method_name: str,
        event_dict: EventDict,
    ) -> EventDict:
        event_dict.setdefault("service", settings.app_name)
        event_dict.setdefault("environment", settings.environment)
        event_dict.setdefault("version", __version__)
        return event_dict

    return _processor


def _inject_trace_context(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    trace_id, span_id = get_current_trace_ids()
    if trace_id is not None:
        event_dict.setdefault("trace_id", trace_id)
    if span_id is not None:
        event_dict.setdefault("span_id", span_id)
    return event_dict


def _make_pii_redaction_processor(redactor: PIIRedactor) -> Processor:
    def _processor(
        _logger: WrappedLogger,
        _method_name: str,
        event_dict: EventDict,
    ) -> EventDict:
        return redactor.redact_mapping(event_dict)

    return _processor


def _resolve_log_level(level_name: str) -> int:
    resolved = getattr(logging, level_name.upper(), None)
    return resolved if isinstance(resolved, int) else logging.INFO


def configure_logging(
    settings: MeliesSettings,
    *,
    redactor: PIIRedactor | None = None,
    stream: TextIO | None = None,
) -> None:
    """Configure `structlog` for strict JSON output with PII redaction and OTel IDs.

    Every log record emitted through `get_logger()` passes through the active
    `PIIRedactor` before JSON serialization so raw user PII never reaches stdout
    or Cloud Logging.
    """
    active_redactor = redactor or default_redactor()
    level = _resolve_log_level(settings.log_level)
    target_stream = stream if stream is not None else sys.stdout

    shared_processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
        _make_service_metadata_processor(settings),
        _inject_trace_context,
        _make_pii_redaction_processor(active_redactor),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(sort_keys=True),
    ]

    structlog.configure(
        processors=shared_processors,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.WriteLoggerFactory(file=target_stream),
        cache_logger_on_first_use=False,
    )

    # Align stdlib logging (uvicorn, httpx, ADK) to the configured level cleanly.
    root_logger = logging.getLogger()
    root_logger.setLevel(level)


def get_logger(name: str | None = None, **initial_values: Any) -> Any:
    """Return a structured `structlog` logger bound with optional metadata."""
    logger = structlog.get_logger(name) if name else structlog.get_logger()
    if initial_values:
        return logger.bind(**initial_values)
    return logger


def bind_request_context(
    *,
    request_id: str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
) -> None:
    """Bind per-request correlation metadata into `structlog.contextvars`.

    Raw `user_id` values are hashed into a pseudonymous `user_id_hash` so usernames
    or email-like profile IDs are never written directly into log entries.
    """
    payload: dict[str, str] = {}
    if request_id is not None:
        payload["request_id"] = request_id
    if session_id is not None:
        payload["session_id"] = session_id
    if user_id is not None:
        payload["user_id_hash"] = hash_user_id(user_id)
    if payload:
        structlog.contextvars.bind_contextvars(**payload)


def clear_request_context() -> None:
    """Clear per-request correlation metadata from `structlog.contextvars`."""
    structlog.contextvars.clear_contextvars()
