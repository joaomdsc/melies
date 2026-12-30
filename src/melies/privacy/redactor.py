"""Local deterministic PII scrubber for Melies logging and memory pipelines.

Actively scrubs emails, French/international phone numbers, fidelity/payment card
serial numbers, IBANs, secrets/tokens, exact French street addresses, and
self-disclosed personal names BEFORE writing to structured logs or persistent
memory, while explicitly preserving safe Parisian cinema context (arrondissements,
neighborhoods, metro stations, public cinema addresses, and director/actor names).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

REDACTED_EMAIL = "[REDACTED_EMAIL]"
REDACTED_PHONE = "[REDACTED_PHONE]"
REDACTED_CARD_ID = "[REDACTED_CARD_ID]"
REDACTED_IBAN = "[REDACTED_IBAN]"
REDACTED_SECRET = "[REDACTED_SECRET]"  # noqa: S105
REDACTED_STREET = "[REDACTED_STREET]"
REDACTED_NAME = "[REDACTED_NAME]"

# Mapping keys whose values represent public cinema catalog data (not user PII).
PUBLIC_CATALOG_KEYS: frozenset[str] = frozenset(
    {
        "public_address",
        "cinema_address",
        "venue_address",
        "cinema_name",
        "director",
        "directors",
        "actor",
        "actors",
        "cast",
        "top_cast",
        "movie_title",
        "original_title",
        "neighborhood",
        "nearest_metros",
        "arrondissement",
    }
)

# Mapping keys whose values must always be scrubbed regardless of format.
ALWAYS_REDACT_KEY_TOKENS: dict[str, str] = {
    "api_key": REDACTED_SECRET,
    "apikey": REDACTED_SECRET,
    "secret": REDACTED_SECRET,
    "token": REDACTED_SECRET,
    "password": REDACTED_SECRET,
    "authorization": REDACTED_SECRET,
    "email": REDACTED_EMAIL,
    "phone": REDACTED_PHONE,
    "telephone": REDACTED_PHONE,
    "card_number": REDACTED_CARD_ID,
    "pass_number": REDACTED_CARD_ID,
    "iban": REDACTED_IBAN,
    "street_address": REDACTED_STREET,
    "home_address": REDACTED_STREET,
    "work_address": REDACTED_STREET,
}

# Pre-compiled patterns ordered from most specific to broadest.
_GOOGLE_API_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")
_BEARER_TOKEN_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}\b")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_GENERIC_API_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")
_INLINE_SECRET_RE = re.compile(
    r"(?i)\b((?:api[_-]?key|secret|access[_-]?token|password)\s*[:=]\s*['\"]?)"
    r"([A-Za-z0-9._~+/=-]{8,})(['\"]?)"
)

_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[\s-]?[A-Z0-9]{4}){3,7}(?:[\s-]?[A-Z0-9]{1,4})?\b")

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# Labeled fidelity/subscription card serial numbers (preserves pass name like "UGC Illimité").
_LABELED_CARD_ID_RE = re.compile(
    r"(?i)(\b(?:carte|card|pass|ugc|path[eé]|cip|abonn[eé]|abonnement|membre|member)"
    r"(?:\s+(?:illimit[eé]|cin[eé]pass|libre|cip|num[eé]ro|id|number|n[°o]\.?|#))*"
    r"\s*(?:n[°o]\.?|#|id|num[eé]ro)?\s*[:#]?\s*)"
    r"((?=[A-Z0-9-]*\d{3,})[A-Z0-9]{2,}(?:[\s-][A-Z0-9]{2,}){1,5}|(?:\d[\s-]?){8,19}\d)\b"
)

# Standalone 13-19 digit candidates checked with Luhn algorithm.
_CARD_CANDIDATE_RE = re.compile(r"\b(?:\d[\s-]?){12,18}\d\b")

# French (+33 / 0X) and international E.164 phone numbers.
_FRENCH_INTL_PHONE_RE = re.compile(r"(?<!\w)\+33[\s.-]?(?:\(0\)[\s.-]?)?[1-9](?:[\s.-]?\d{2}){4}\b")
_FRENCH_LOCAL_PHONE_RE = re.compile(r"\b0[1-9](?:[\s.-]?\d{2}){4}\b")
_GENERIC_INTL_PHONE_RE = re.compile(
    r"(?<!\w)\+(?!33\b)\d{1,3}[\s.-]?(?:\(?\d{1,4}\)?[\s.-]?){2,4}\d{2,4}\b"
)

# Exact French street address: house number + street type + street name, stopping
# before Paris arrondissements (11e, 75011), commas, periods, or connecting clauses.
_STREET_TYPES = (
    r"rue|avenue|av\.?|boulevard|bd\.?|blvd\.?|place|pl\.?|impasse|"
    r"all[eé]e|passage|quai|cours|chauss[eé]e|faubourg|square|villa|cit[eé]"
)
_FRENCH_STREET_RE = re.compile(
    rf"(?i)\b\d{{1,4}}(?:\s*(?:bis|ter|quater))?\s+(?:{_STREET_TYPES})\s+"
    r"(?:(?:de\s+la|de\s+l['\u2019]|des|du|de|d['\u2019]|au|aux)\s+)?"
    r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'\u2019-]*"
    r"(?:\s+(?:de\s+la|de\s+l['\u2019]|des|du|de|d['\u2019]|et|le|la|les|"
    r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'\u2019-]*)){0,5}"
    r"(?=\s*(?:[,;.!?()]|\bdans\s+le\b|\bin\s+the\b|\bnear\b|\bpr[eè]s\b|"
    r"\b\d{1,2}(?:er|e|[eè]me)\b|\b750\d{2}\b|\bParis\b|$))"
)

# Self-disclosed user personal names ("My name is ...", "Je m'appelle ...").
# Only the disclosure prefix is case-insensitive; the captured name requires Title Case.
_EXPLICIT_NAME_DISCLOSURE_RE = re.compile(
    r"((?i:\b(?:my\s+name\s+is|je\s+m['\u2019]appelle|call\s+me|moi\s+c['\u2019]est))\s+)"
    r"([A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'-]+(?:\s+[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'-]+){0,2})\b"
)

# Stricter pattern for "I'm First Last" (requires two Title-Case name tokens).
_IM_FULL_NAME_RE = re.compile(
    r"(\b(?:I['\u2019]m|I\s+am|Je\s+suis)\s+)"
    r"([A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'-]+\s+[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'-]+)\b"
)

# Non-name capitalized phrases that must never be mistaken for user names.
_NON_NAME_PHRASES: frozenset[str] = frozenset(
    {
        "paris",
        "quartier latin",
        "saint germain",
        "saint michel",
        "le champo",
        "le louxor",
        "grand rex",
        "nouvelle vague",
        "art et essai",
        "ugc illimité",
        "ugc illimite",
        "carte cip",
        "pathe cinepass",
        "pathé cinépass",
        "cinematheque francaise",
        "cinémathèque française",
    }
)


def _passes_luhn(number_str: str) -> bool:
    """Return True if the digits in `number_str` pass the Luhn checksum."""
    digits = [int(ch) for ch in number_str if ch.isdigit()]
    if not (13 <= len(digits) <= 19):
        return False
    checksum = 0
    parity = len(digits) % 2
    for idx, digit in enumerate(digits):
        if idx % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        checksum += digit
    return checksum % 10 == 0


def hash_user_id(user_id: str) -> str:
    """Return a deterministic pseudonymous hash suitable for structured logs."""
    digest = hashlib.sha256(user_id.strip().lower().encode("utf-8")).hexdigest()[:12]
    return f"usr_{digest}"


class PIIRedactor(Protocol):
    """Protocol for scrubbing sensitive data before logging or storage."""

    def redact_text(
        self,
        text: str,
        *,
        preserve_terms: Iterable[str] | None = None,
        redact_streets: bool = True,
        redact_names: bool = True,
    ) -> str:
        """Return `text` with PII replaced by typed placeholder tokens."""
        ...

    def redact_value(
        self,
        value: Any,
        *,
        key_hint: str | None = None,
        preserve_terms: Iterable[str] | None = None,
    ) -> Any:
        """Recursively scrub strings, mappings, and sequences."""
        ...

    def redact_mapping(
        self,
        data: Mapping[str, Any],
        *,
        preserve_terms: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Return a shallow-copied, recursively scrubbed dict representation."""
        ...


class DeterministicPIIRedactor:
    """Zero-dependency local deterministic PII scrubber tuned for Paris cinema dialogue.

    Guarantees fast, offline, reproducible scrubbing across both `structlog` JSON
    logging and persistent memory storage with zero external API latency or cost.
    """

    def __init__(self, *, extra_preserve_terms: Iterable[str] = ()) -> None:
        self._base_preserve: frozenset[str] = frozenset(
            term.strip().lower() for term in extra_preserve_terms if term.strip()
        )

    def _build_preserve_set(self, preserve_terms: Iterable[str] | None) -> frozenset[str]:
        if not preserve_terms:
            return self._base_preserve
        extra = {term.strip().lower() for term in preserve_terms if term.strip()}
        return self._base_preserve | extra

    def redact_text(
        self,
        text: str,
        *,
        preserve_terms: Iterable[str] | None = None,
        redact_streets: bool = True,
        redact_names: bool = True,
    ) -> str:
        """Scrub PII from `text` while preserving allowlisted cinema and Paris terms."""
        if not text:
            return text

        preserved = self._build_preserve_set(preserve_terms)
        result = text

        # 1. Secrets, API keys, JWTs, Bearer tokens
        result = _GOOGLE_API_KEY_RE.sub(REDACTED_SECRET, result)
        result = _BEARER_TOKEN_RE.sub(f"Bearer {REDACTED_SECRET}", result)
        result = _JWT_RE.sub(REDACTED_SECRET, result)
        result = _GENERIC_API_KEY_RE.sub(REDACTED_SECRET, result)
        result = _INLINE_SECRET_RE.sub(rf"\1{REDACTED_SECRET}\3", result)

        # 2. IBANs (require >= 14 alphanumeric chars to avoid false positives)
        def _replace_iban(match: re.Match[str]) -> str:
            compact = re.sub(r"[\s-]", "", match.group(0))
            if 14 <= len(compact) <= 34:
                return REDACTED_IBAN
            return match.group(0)

        result = _IBAN_RE.sub(_replace_iban, result)

        # 3. Email addresses
        result = _EMAIL_RE.sub(REDACTED_EMAIL, result)

        # 4. Fidelity / pass serial numbers & Luhn-valid payment cards
        result = _LABELED_CARD_ID_RE.sub(rf"\1{REDACTED_CARD_ID}", result)

        def _replace_luhn_card(match: re.Match[str]) -> str:
            candidate = match.group(0)
            return REDACTED_CARD_ID if _passes_luhn(candidate) else candidate

        result = _CARD_CANDIDATE_RE.sub(_replace_luhn_card, result)

        # 5. French & international phone numbers
        result = _FRENCH_INTL_PHONE_RE.sub(REDACTED_PHONE, result)
        result = _FRENCH_LOCAL_PHONE_RE.sub(REDACTED_PHONE, result)

        def _replace_intl_phone(match: re.Match[str]) -> str:
            digits_count = sum(ch.isdigit() for ch in match.group(0))
            return REDACTED_PHONE if digits_count >= 9 else match.group(0)

        result = _GENERIC_INTL_PHONE_RE.sub(_replace_intl_phone, result)

        # 6. Exact French street addresses (unless allowlisted as public cinema address)
        if redact_streets:

            def _replace_street(match: re.Match[str]) -> str:
                matched = match.group(0).strip().lower()
                if any(matched == term or matched in term for term in preserved):
                    return match.group(0)
                return REDACTED_STREET

            result = _FRENCH_STREET_RE.sub(_replace_street, result)

        # 7. Self-disclosed personal names (skip allowlisted directors/actors/places)
        if redact_names:

            def _replace_name(match: re.Match[str]) -> str:
                prefix, candidate = match.group(1), match.group(2)
                normalized = candidate.strip().lower()
                if normalized in preserved or normalized in _NON_NAME_PHRASES:
                    return match.group(0)
                return f"{prefix}{REDACTED_NAME}"

            result = _EXPLICIT_NAME_DISCLOSURE_RE.sub(_replace_name, result)
            result = _IM_FULL_NAME_RE.sub(_replace_name, result)

        return result

    def _sensitive_token_for_key(self, key_hint: str | None) -> str | None:
        if not key_hint:
            return None
        normalized = key_hint.strip().lower()
        if normalized in PUBLIC_CATALOG_KEYS:
            return None
        for key_fragment, token in ALWAYS_REDACT_KEY_TOKENS.items():
            if key_fragment in normalized:
                return token
        return None

    def redact_value(
        self,
        value: Any,
        *,
        key_hint: str | None = None,
        preserve_terms: Iterable[str] | None = None,
    ) -> Any:
        """Recursively scrub PII from strings, mappings, lists, tuples, and sets."""
        forced_token = self._sensitive_token_for_key(key_hint)
        if forced_token is not None and value is not None:
            return forced_token

        if isinstance(value, str):
            if key_hint and key_hint.strip().lower() in PUBLIC_CATALOG_KEYS:
                # Still redact leaked secrets/emails/phones even in catalog fields,
                # while preserving the public street address or artist name.
                return self.redact_text(
                    value,
                    preserve_terms=preserve_terms,
                    redact_streets=False,
                    redact_names=False,
                )
            return self.redact_text(value, preserve_terms=preserve_terms)

        if isinstance(value, Mapping):
            return self.redact_mapping(value, preserve_terms=preserve_terms)

        if isinstance(value, list):
            return [
                self.redact_value(item, key_hint=key_hint, preserve_terms=preserve_terms)
                for item in value
            ]

        if isinstance(value, tuple):
            return tuple(
                self.redact_value(item, key_hint=key_hint, preserve_terms=preserve_terms)
                for item in value
            )

        return value

    def redact_mapping(
        self,
        data: Mapping[str, Any],
        *,
        preserve_terms: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Return a new dict with all values scrubbed according to key and content rules."""
        return {
            str(k): self.redact_value(v, key_hint=str(k), preserve_terms=preserve_terms)
            for k, v in data.items()
        }


_DEFAULT_REDACTOR = DeterministicPIIRedactor()


def default_redactor() -> DeterministicPIIRedactor:
    """Return the shared default `DeterministicPIIRedactor` instance."""
    return _DEFAULT_REDACTOR
