"""Payment settings, merchant details and the payments switch.

Settings and the merchant record are ``AppConfig`` items (``PAYMENT/SETTINGS`` and
``PAYMENT/MERCHANT``). Reads are cached for 60 seconds, so a change takes effect within a
minute without a redeploy.
"""

import os
import re
import time
from decimal import Decimal
from typing import Any, Callable, Dict, Optional, Tuple

from botocore.exceptions import ClientError

from dynamodb_utils import get_item, get_table
from models import TourStatus, utc_now_iso
from validation import ValidationError, validate_email

from foundation import audit
from foundation.defaults import SETTINGS_DEFAULTS, default_mode
from foundation.errors import PaymentError
from integration.secrets import credential_status

SETTINGS_ID = "SETTINGS"
MERCHANT_ID = "MERCHANT"
CACHE_SECONDS = 60
# Keeps numbers far inside DynamoDB's precision.
MAX_NUMBER = 10**12
MOCK_PAYEE_NAME = "Cycling Tour (Mock)"

MERCHANT_FIELDS = (
    "merchantId",
    "displayName",
    "payeeVpa",
    "settlementAccountMasked",
    "provider",
    "contactName",
    "contactEmail",
    "contactPhone",
)
_PAYEE_VPA = re.compile(r"[A-Za-z0-9._-]{2,256}@[A-Za-z][A-Za-z0-9.-]{1,63}")
# Mask characters followed by at most the last four digits.
_MASKED_ACCOUNT = re.compile(r"(?=.{1,34}$)[Xx*\- ]*\d{0,4}")
# Used in the SSM path of the provider's credentials.
_PROVIDER = re.compile(r"[a-z][a-z0-9-]{0,29}")
_PHONE = re.compile(r"\+?[0-9][0-9 -]{5,18}[0-9]")

_cache: Dict[str, Tuple[float, Optional[Dict[str, Any]]]] = {}


def clear_cache() -> None:
    """Drop the cached configuration of this Lambda container."""
    _cache.clear()


def _plain(value: Any) -> Any:
    """Convert DynamoDB numbers back to ``int``/``float``."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _key(config_id: str) -> Dict[str, str]:
    return {"configType": audit.CONFIG_TYPE, "configId": config_id}


def _cached_item(config_id: str) -> Optional[Dict[str, Any]]:
    entry = _cache.get(config_id)
    if entry and entry[0] > time.monotonic():
        return entry[1]
    item = get_item("APP_CONFIG_TABLE", _key(config_id))
    _cache[config_id] = (time.monotonic() + CACHE_SECONDS, item)
    return item


def _current_item(config_id: str) -> Optional[Dict[str, Any]]:
    """Uncached, strongly consistent read used as the base of an update."""
    response = get_table("APP_CONFIG_TABLE").get_item(
        Key=_key(config_id), ConsistentRead=True
    )
    return response.get("Item")


def allowed_modes() -> list:
    """Gateway modes this environment may use. Empty (nothing allowed) when unset."""
    raw = os.environ.get("PAYMENT_ALLOWED_MODES", "")
    return [mode.strip() for mode in raw.split(",") if mode.strip()]


def _settings_from(item: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    defaults = {
        **SETTINGS_DEFAULTS,
        "mode": default_mode(os.environ.get("ENVIRONMENT", "dev")),
    }
    return {**defaults, **_plain((item or {}).get("config", {}))}


def get_settings() -> Dict[str, Any]:
    """Stored settings over the defaults (cached)."""
    return _settings_from(_cached_item(SETTINGS_ID))


def get_merchant() -> Dict[str, Any]:
    """Stored merchant fields, ``{}`` when never saved (cached)."""
    return _plain((_cached_item(MERCHANT_ID) or {}).get("config", {}))


def _platform_enabled(settings: Dict[str, Any]) -> bool:
    return settings["enabled"] is True and settings["mode"] in allowed_modes()


def payments_available(tour: Optional[Dict[str, Any]]) -> bool:
    """Whether new online payments and requests may be made for the tour."""
    return (
        _platform_enabled(get_settings())
        and (tour or {}).get("paymentsEnabled") is True
    )


def payment_config() -> Dict[str, Any]:
    """What any signed-in app user may know about payments."""
    settings = get_settings()
    display_name = get_merchant().get("displayName")
    if not display_name and settings["mode"] == "MOCK":
        display_name = MOCK_PAYEE_NAME
    return {
        "enabled": _platform_enabled(settings),
        "mode": settings["mode"],
        "merchantDisplayName": display_name,
    }


# ----------------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------------


def _integer(value: Any, field: str, minimum: int = 1, maximum: int = MAX_NUMBER):
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise ValidationError(
            f"{field} must be an integer from {minimum} to {maximum}",
        )


def _integer_object(value: Any, field: str, keys: Tuple[str, ...]) -> None:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValidationError(f"{field} must have exactly: {', '.join(keys)}")
    for key in keys:
        _integer(value[key], f"{field}.{key}")


def _boolean(value: Any, field: str) -> None:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be a boolean")


def _backoff(value: Any, field: str) -> None:
    if not isinstance(value, list) or not 1 <= len(value) <= 50:
        raise ValidationError(f"{field} must be a list of 1 to 50 integers")
    for entry in value:
        _integer(entry, field)


def _mode(value: Any, field: str) -> None:
    if value not in allowed_modes():
        raise PaymentError(
            "MODE_NOT_ALLOWED",
            f"{field} must be one of the modes allowed in this environment",
            422,
            {"allowedModes": allowed_modes()},
        )


_SETTINGS_RULES: Dict[str, Callable[[Any, str], None]] = {
    "enabled": _boolean,
    "mode": _mode,
    "maxAmountPaise": lambda v, f: _integer(v, f, minimum=100),
    "sessionTtlMinutes": _integer,
    "pollIntervalMinutes": _integer,
    "pollBackoffMinutes": _backoff,
    "pollLimitHours": _integer,
    "settlementFetchHourIst": lambda v, f: _integer(v, f, minimum=0, maximum=23),
    "settlementMissingAfterDays": _integer,
    "riderRateLimit": lambda v, f: _integer_object(v, f, ("count", "windowMinutes")),
    "mock": lambda v, f: _integer_object(
        v, f, ("feeBps", "taxBps", "refundDelaySeconds")
    ),
}


def _require_known_fields(body: Dict[str, Any], known) -> None:
    if not body:
        raise ValidationError("At least one field is required")
    unknown = sorted(set(body) - set(known))
    if unknown:
        raise ValidationError(f"Unknown fields: {', '.join(unknown)}")


def validate_settings_update(body: Dict[str, Any]) -> None:
    """Validate a partial settings update."""
    _require_known_fields(body, _SETTINGS_RULES)
    for field, value in body.items():
        _SETTINGS_RULES[field](value, field)


def _settings_view(item: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        **_settings_from(item),
        "allowedModes": allowed_modes(),
        "updatedAt": (item or {}).get("updatedAt"),
        "updatedBy": (item or {}).get("updatedBy"),
    }


def settings_view() -> Dict[str, Any]:
    """Settings as returned by the management API (uncached)."""
    return _settings_view(_current_item(SETTINGS_ID))


def update_settings(body: Dict[str, Any], actor: str) -> Dict[str, Any]:
    """Apply a partial settings update and return the new settings."""
    validate_settings_update(body)
    current = _current_item(SETTINGS_ID)
    item = audit.save_config(
        SETTINGS_ID, current, {**_settings_from(current), **body}, actor
    )
    clear_cache()
    return _settings_view(item)


# ----------------------------------------------------------------------------
# Merchant
# ----------------------------------------------------------------------------


def _matches(pattern: re.Pattern, description: str) -> Callable[[str, str], None]:
    def check(value: str, field: str) -> None:
        if not pattern.fullmatch(value):
            raise ValidationError(f"{field} must be {description}")

    return check


def _text(value: str, field: str) -> None:
    if len(value) > 100:
        raise ValidationError(f"{field} must be at most 100 characters")


_MERCHANT_RULES: Dict[str, Callable[[str, str], None]] = {
    "merchantId": _text,
    "displayName": _text,
    "payeeVpa": _matches(_PAYEE_VPA, "in name@handle form"),
    "settlementAccountMasked": _matches(
        _MASKED_ACCOUNT, "masked, showing at most the last 4 digits"
    ),
    "provider": _matches(_PROVIDER, "lower-case letters, digits and hyphens"),
    "contactName": _text,
    "contactEmail": lambda v, _f: validate_email(v),
    "contactPhone": _matches(_PHONE, "a phone number"),
}


def validate_merchant_update(body: Dict[str, Any]) -> None:
    """Validate a partial merchant update. Credentials are not merchant fields."""
    _require_known_fields(body, MERCHANT_FIELDS)
    for field, value in body.items():
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"{field} must be a non-empty string")
        _MERCHANT_RULES[field](value, field)


def _merchant_view(item: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    merchant = _plain((item or {}).get("config", {}))
    mode = get_settings()["mode"]
    provider = "mock" if mode == "MOCK" else merchant.get("provider")
    return {
        **{field: merchant.get(field) for field in MERCHANT_FIELDS},
        "updatedAt": (item or {}).get("updatedAt"),
        "updatedBy": (item or {}).get("updatedBy"),
        "credentials": credential_status(provider, mode),
    }


def merchant_view() -> Dict[str, Any]:
    """Merchant details and credential status as returned by the management API."""
    return _merchant_view(_current_item(MERCHANT_ID))


def update_merchant(body: Dict[str, Any], actor: str) -> Dict[str, Any]:
    """Apply a partial merchant update and return the new details."""
    validate_merchant_update(body)
    current = _current_item(MERCHANT_ID)
    merchant = {**_plain((current or {}).get("config", {})), **body}
    item = audit.save_config(MERCHANT_ID, current, merchant, actor)
    clear_cache()
    return _merchant_view(item)


# ----------------------------------------------------------------------------
# Per-tour enable
# ----------------------------------------------------------------------------


def set_tour_payments_enabled(
    tour_id: str, enabled: bool, actor: str
) -> Dict[str, Any]:
    """Switch payments on or off for a provisioned tour."""
    if not get_item("TOUR_MASTER_TABLE", {"tourId": tour_id}):
        raise PaymentError("TOUR_NOT_FOUND", f"Tour '{tour_id}' not found", 404)

    # An archived tour keeps provisionedAt but no longer has tables.
    try:
        get_table("TOUR_MASTER_TABLE").update_item(
            Key={"tourId": tour_id},
            UpdateExpression="SET paymentsEnabled = :enabled, updatedAt = :now",
            ConditionExpression="attribute_exists(provisionedAt) AND #status <> :archived",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":enabled": enabled,
                ":now": utc_now_iso(),
                ":archived": TourStatus.ARCHIVED.value,
            },
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        raise PaymentError(
            "TOUR_NOT_PROVISIONED", f"Tour '{tour_id}' is not provisioned"
        ) from error

    audit.log_audit("TOUR_PAYMENTS_SET", actor, tourId=tour_id, enabled=enabled)
    return {"tourId": tour_id, "paymentsEnabled": enabled}
