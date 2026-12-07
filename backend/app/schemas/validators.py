"""Shared Pydantic field validators for patient profiles and onboarding invitations."""

import re

_PHONE_CLEAN_RE = re.compile(r"[\s\-().]+")
_PHONE_E164_RE = re.compile(r"^\+?[1-9]\d{6,14}$")
ALLOWED_BLOOD_GROUPS = frozenset({"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"})


def normalize_optional_phone(value: object) -> str | None:
    """Normalize and validate an optional international phone number."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Phone number must be a string.")
    stripped = value.strip()
    if not stripped:
        return None
    compact = _PHONE_CLEAN_RE.sub("", stripped)
    if not _PHONE_E164_RE.match(compact):
        raise ValueError(
            "Phone number must contain 7 to 15 digits (optionally prefixed with '+')."
        )
    return compact


def normalize_optional_text(value: object, *, min_len: int = 1) -> str | None:
    """Trim optional string inputs and coerce empty strings to None."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Value must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) < min_len:
        raise ValueError(f"Value must contain at least {min_len} characters.")
    return cleaned
