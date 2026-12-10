"""Shared helpers for the ADMINISTRATOR personal-code endpoints."""

import re
from typing import Any, Dict, Optional

from dynamodb_utils import query_items
from validation import ValidationError, normalize_personal_code

PERSONAL_CODE_PATTERN = re.compile(r"^[A-Z0-9]{1,20}$")
PROFILE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
PROFILE_SUMMARY_FIELDS = ("profileId", "name", "email", "personalCode", "updatedAt")


def profile_summary(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Only the fields the screen needs (data minimisation)."""
    summary = {field: profile.get(field) for field in PROFILE_SUMMARY_FIELDS}
    summary["missingPersonalCode"] = not profile.get("personalCode")
    return summary


def validate_profile_id(profile_id: Any) -> str:
    if not isinstance(profile_id, str) or not PROFILE_ID_PATTERN.match(profile_id):
        raise ValidationError("profileId is invalid", {"field": "profileId"})
    return profile_id


def _expected_length() -> Optional[int]:
    """Personal-code length of the enabled SUBSTRING ``ID_CODE_FORMAT``, if any."""
    items = query_items(
        table_name_env="APP_CONFIG_TABLE",
        key_condition_expression="configType = :configType",
        expression_values={":configType": "ID_CODE_FORMAT"},
    )
    for item in items:
        config = item.get("config") or {}
        if item.get("enabled") is True and config.get("method") == "SUBSTRING":
            length = (config.get("personalCode") or {}).get("length")
            if length:
                return int(length)
    return None


def validate_personal_code(value: Any) -> Optional[str]:
    """Normalise and validate a personal code; None clears it."""
    code = normalize_personal_code(value)
    if code is None:
        return None
    if not PERSONAL_CODE_PATTERN.match(code):
        raise ValidationError(
            "personalCode must be 1-20 letters or digits",
            {"field": "personalCode"},
        )
    expected = _expected_length()
    if expected and len(code) != expected:
        raise ValidationError(
            f"personalCode must be {expected} characters long (ID code format)",
            {"field": "personalCode", "expectedLength": expected},
        )
    return code
