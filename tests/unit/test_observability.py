"""Unit tests for structured JSON logging, PII scrubbing, and trace correlation."""

from __future__ import annotations

import io
import json

from melies.config.settings import MeliesSettings
from melies.observability.logging import (
    bind_request_context,
    configure_logging,
    get_logger,
)
from melies.observability.tracing import configure_tracing
from melies.privacy.redactor import REDACTED_EMAIL, REDACTED_STREET


def test_structured_json_logging_scrubs_pii_and_correlates_otel_spans(
    fixture_settings: MeliesSettings,
) -> None:
    buffer = io.StringIO()
    tracing = configure_tracing(fixture_settings)
    configure_logging(fixture_settings, stream=buffer)

    bind_request_context(
        request_id="req-123",
        session_id="sess-456",
        user_id="camille@paris.fr",
    )

    logger = get_logger("melies.test")
    tracer = tracing.get_tracer("melies.test")

    with tracer.start_as_current_span("melies.request.chat"):
        logger.info(
            "agent.intent",
            agent_name="paris_scene_agent",
            model_name="gemini-2.5-flash",
            user_message="Reach me at camille@paris.fr or 12 rue de la Roquette dans le 11e",
            public_address="51 rue des Écoles, 75005 Paris",
        )

    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1

    record = json.loads(lines[0])
    assert record["event"] == "agent.intent"
    assert record["level"] == "info"
    assert record["service"] == "melies"
    assert record["environment"] == "test"
    assert "timestamp" in record
    assert record["request_id"] == "req-123"
    assert record["session_id"] == "sess-456"

    # Raw user_id is hashed into user_id_hash
    assert "user_id" not in record
    assert record["user_id_hash"].startswith("usr_")
    assert "camille@paris.fr" not in json.dumps(record)

    # PII scrubbed, Paris arrondissement and public cinema address preserved
    assert REDACTED_EMAIL in record["user_message"]
    assert REDACTED_STREET in record["user_message"]
    assert "11e" in record["user_message"]
    assert record["public_address"] == "51 rue des Écoles, 75005 Paris"

    # Active OpenTelemetry trace_id and span_id injected
    assert len(record["trace_id"]) == 32
    assert len(record["span_id"]) == 16

    tracing.shutdown()
