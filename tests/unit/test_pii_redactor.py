"""Unit tests for DeterministicPIIRedactor preserving Paris cinema context."""

from __future__ import annotations

from melies.privacy.redactor import (
    REDACTED_CARD_ID,
    REDACTED_EMAIL,
    REDACTED_IBAN,
    REDACTED_NAME,
    REDACTED_PHONE,
    REDACTED_SECRET,
    REDACTED_STREET,
    DeterministicPIIRedactor,
    hash_user_id,
)


def test_redacts_emails_phones_secrets_and_ibans() -> None:
    redactor = DeterministicPIIRedactor()
    raw = (
        "Email jean.dupont@example.fr, phone +33 6 12 34 56 78 or 01.43.25.00.00, "
        "IBAN FR76 3000 6000 0112 3456 7890 189, "
        "key AIzaSyA1234567890abcdefghijkLMNOPQRST, "
        "header Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTYifQ.sig123456789"
    )
    scrubbed = redactor.redact_text(raw)

    assert "jean.dupont@example.fr" not in scrubbed
    assert "01.43.25.00.00" not in scrubbed
    assert "6 12 34 56 78" not in scrubbed
    assert "FR76" not in scrubbed
    assert "AIzaSyA" not in scrubbed
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in scrubbed

    assert REDACTED_EMAIL in scrubbed
    assert scrubbed.count(REDACTED_PHONE) == 2
    assert REDACTED_IBAN in scrubbed
    assert REDACTED_SECRET in scrubbed


def test_redacts_fidelity_card_ids_and_luhn_cards_while_preserving_pass_names() -> None:
    redactor = DeterministicPIIRedactor()
    raw = (
        "My UGC Illimité n° 9876-5432-1098 is active, and my Carte CIP #AB12-998811 too. "
        "Backup Visa 4532 0151 1283 0366."
    )
    scrubbed = redactor.redact_text(raw)

    assert "UGC Illimité" in scrubbed
    assert "Carte CIP" in scrubbed
    assert "9876-5432-1098" not in scrubbed
    assert "AB12-998811" not in scrubbed
    assert "4532 0151 1283 0366" not in scrubbed
    assert scrubbed.count(REDACTED_CARD_ID) == 3


def test_redacts_street_address_but_preserves_paris_arrondissement_metro_and_times() -> None:
    redactor = DeterministicPIIRedactor()
    raw = (
        "I live at 12 rue de la Roquette dans le 11e near Bastille (75011), "
        "Métro Ledru-Rollin. Want a 1960 Nouvelle Vague movie at 20:15 in VOSTFR."
    )
    scrubbed = redactor.redact_text(raw)

    assert "12 rue de la Roquette" not in scrubbed
    assert REDACTED_STREET in scrubbed
    assert "11e" in scrubbed
    assert "Bastille" in scrubbed
    assert "75011" in scrubbed
    assert "Métro Ledru-Rollin" in scrubbed
    assert "1960" in scrubbed
    assert "20:15" in scrubbed
    assert "VOSTFR" in scrubbed


def test_redacts_user_name_disclosure_without_scrubbing_directors_or_cinemas() -> None:
    redactor = DeterministicPIIRedactor()
    raw = (
        "Bonjour, je m'appelle Camille Laurent et j'adore Jean-Luc Godard et Agnès Varda "
        "au Le Champo. My name is Marc Moreau."
    )
    scrubbed = redactor.redact_text(
        raw,
        preserve_terms=["Jean-Luc Godard", "Agnès Varda", "Le Champo"],
    )

    assert "Camille Laurent" not in scrubbed
    assert "Marc Moreau" not in scrubbed
    assert scrubbed.count(REDACTED_NAME) == 2
    assert "Jean-Luc Godard" in scrubbed
    assert "Agnès Varda" in scrubbed
    assert "Le Champo" in scrubbed


def test_redact_mapping_protects_public_catalog_keys_and_masks_sensitive_keys() -> None:
    redactor = DeterministicPIIRedactor()
    payload = {
        "cinema_name": "Le Champo",
        "public_address": "51 rue des Écoles, 75005 Paris",
        "director": "Jean-Luc Godard",
        "home_address": "18 avenue Parmentier",
        "user_email": "camille@example.com",
        "api_key": "raw-short-secret",
        "nested": {"notes": ["Call me at 06 99 88 77 66 near Odéon"]},
    }

    scrubbed = redactor.redact_mapping(payload)
    assert scrubbed["cinema_name"] == "Le Champo"
    assert scrubbed["public_address"] == "51 rue des Écoles, 75005 Paris"
    assert scrubbed["director"] == "Jean-Luc Godard"
    assert scrubbed["home_address"] == REDACTED_STREET
    assert scrubbed["user_email"] == REDACTED_EMAIL
    assert scrubbed["api_key"] == REDACTED_SECRET
    assert scrubbed["nested"]["notes"][0] == f"Call me at {REDACTED_PHONE} near Odéon"


def test_hash_user_id_is_deterministic_and_pseudonymous() -> None:
    first = hash_user_id("Camille@Example.com")
    second = hash_user_id("  camille@example.com ")
    assert first == second
    assert first.startswith("usr_")
    assert "camille" not in first
