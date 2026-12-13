"""
Payment rules of event activities.

The common layer only knows the payment *data* on events: an activity's ``payment``
block, the definition's locked activities and a record's ``paymentOrderId``. It never
imports the payments layer.

- ``payment``: ``{enabled, amountPaise, description, onSuccessStatus?}``. Allowed on
  activities with no effect or ``CAPTURE_INPUT``. A payment cannot carry record data,
  so required inputs, variant options and per-option prices are rejected.
- ``paymentLockedActivityIds``: activities with a payment order. Their ``payment``
  block cannot change and they cannot be removed.
- A record with ``paymentOrderId`` was written by a payment and cannot be cancelled.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional

from applicant_service import can_transition, eligible_statuses
from dynamodb_utils import get_item
from models import ActivityEffect, ApplicantStatus, ParticipantScope
from validation import ValidationError

PAYMENT_FIELDS = frozenset({"enabled", "amountPaise", "description", "onSuccessStatus"})
PAYMENT_EFFECTS = frozenset(
    {None, ActivityEffect.NONE.value, ActivityEffect.CAPTURE_INPUT.value}
)
MIN_AMOUNT_PAISE = 100
# Used until an administrator stores PAYMENT/SETTINGS.maxAmountPaise.
DEFAULT_MAX_AMOUNT_PAISE = 50000000
MAX_DESCRIPTION_LENGTH = 200
# Registering needs a Rider ID and withdrawing is its own decision, so a payment does neither.
EXCLUDED_TARGET_STATUSES = frozenset(
    {ApplicantStatus.REGISTERED.value, ApplicantStatus.WITHDRAWN.value}
)
OPTION_PRICE_FIELDS = frozenset({"price", "pricePaise", "amountPaise"})
# Request fields an occurrence override must not accept.
OVERRIDE_PAYMENT_FIELDS = ("payment", "amountPaise", "onSuccessStatus")


class PaymentRuleError(Exception):
    """A payment rule of an event definition was broken."""

    def __init__(
        self,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
        status_code: int = 422,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.status_code = status_code


def requires_payment(activity: Optional[Dict[str, Any]]) -> bool:
    return ((activity or {}).get("payment") or {}).get("enabled") is True


# ---------------------------------------------------------------------------
# Definition rules
# ---------------------------------------------------------------------------


def _amount(value: Any, field_name: str) -> int:
    # Stored definitions read back from DynamoDB hold Decimal numbers.
    whole = isinstance(value, Decimal) and value == value.to_integral_value()
    if isinstance(value, bool) or not (isinstance(value, int) or whole):
        raise ValidationError(
            "amountPaise must be an integer number of paise",
            {"field": field_name},
        )
    if value < MIN_AMOUNT_PAISE:
        raise ValidationError(
            f"amountPaise must be at least {MIN_AMOUNT_PAISE}",
            {"field": field_name},
        )
    return int(value)


def _description(value: Any, field_name: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value.strip()) > MAX_DESCRIPTION_LENGTH
    ):
        raise ValidationError(
            f"description must be 1-{MAX_DESCRIPTION_LENGTH} characters",
            {"field": field_name},
        )
    return value.strip()


def _target_status(
    value: Any, field_name: str, scope: str, eligible: Optional[List[str]]
) -> str:
    if scope != ParticipantScope.APPLICANT.value:
        raise ValidationError(
            "onSuccessStatus is only allowed on APPLICANT events",
            {"field": field_name},
        )
    if not isinstance(value, str) or value in EXCLUDED_TARGET_STATUSES:
        raise ValidationError(
            "onSuccessStatus must be an applicant status other than "
            f"{' or '.join(sorted(EXCLUDED_TARGET_STATUSES))}",
            {"field": field_name},
        )
    blocked = sorted(
        status
        for status in eligible_statuses({"eligibleStatuses": eligible})
        if not can_transition(status, value)
    )
    if blocked:
        raise ValidationError(
            f"onSuccessStatus {value} is not allowed from every eligible status; "
            "set eligibleStatuses to statuses that can move to it",
            {"field": field_name, "statuses": blocked},
        )
    return value


def _check_payable(
    activity: Dict[str, Any],
    effect: Optional[str],
    input_fields: Optional[List[Dict[str, Any]]],
    prefix: str,
) -> None:
    """Reject activities a payment cannot complete."""

    def not_allowed(message: str, field_name: str) -> PaymentRuleError:
        return PaymentRuleError(
            "PAYMENT_NOT_ALLOWED_FOR_EFFECT", message, {"field": field_name}
        )

    if effect not in PAYMENT_EFFECTS:
        raise not_allowed(
            f"Payment is not allowed on {effect} activities", f"{prefix}.effect"
        )
    for raw_field in activity.get("inputFields") or []:
        if any(
            OPTION_PRICE_FIELDS.intersection(option)
            for option in raw_field.get("options") or []
        ):
            raise not_allowed(
                "Per-option prices are not supported; make each priced item its own activity",
                f"{prefix}.inputFields",
            )
    if any(field.get("required") for field in input_fields or []):
        raise not_allowed(
            "A payment activity cannot have required inputs: they are not collected "
            "when paying",
            f"{prefix}.inputFields",
        )
    if activity.get("variantOptions"):
        raise not_allowed(
            "A payment activity cannot have variant options: they are not collected "
            "when paying",
            f"{prefix}.variantOptions",
        )


def normalise_payment(
    activity: Dict[str, Any],
    *,
    effect: Optional[str],
    scope: str,
    eligible: Optional[List[str]],
    input_fields: Optional[List[Dict[str, Any]]],
    prefix: str,
) -> Optional[Dict[str, Any]]:
    """Validate one activity's ``payment`` block (absent -> None).

    ``effect``, ``eligible`` and ``input_fields`` are the already validated values.
    """
    payment = activity.get("payment")
    if payment is None:
        return None
    field_name = f"{prefix}.payment"
    if not isinstance(payment, dict):
        raise ValidationError("payment must be an object", {"field": field_name})
    unknown = sorted(set(payment) - PAYMENT_FIELDS)
    if unknown:
        raise ValidationError(
            f"Unsupported payment field(s): {', '.join(unknown)}",
            {"field": f"{field_name}.{unknown[0]}"},
        )
    enabled = payment.get("enabled")
    if not isinstance(enabled, bool):
        raise ValidationError(
            "payment.enabled must be true or false",
            {"field": f"{field_name}.enabled"},
        )

    result: Dict[str, Any] = {"enabled": enabled}
    if enabled or payment.get("amountPaise") is not None:
        result["amountPaise"] = _amount(
            payment.get("amountPaise"), f"{field_name}.amountPaise"
        )
    if enabled or payment.get("description") is not None:
        result["description"] = _description(
            payment.get("description"), f"{field_name}.description"
        )
    if payment.get("onSuccessStatus") is not None:
        result["onSuccessStatus"] = _target_status(
            payment["onSuccessStatus"],
            f"{field_name}.onSuccessStatus",
            scope,
            eligible,
        )
    if enabled:
        _check_payable(activity, effect, input_fields, prefix)
        if activity.get("selfServiceAllowed") is False:
            raise PaymentRuleError(
                "PAYMENT_REQUIRES_SELF_SERVICE",
                "A payment activity is self-service; selfServiceAllowed cannot be false",
                {"field": f"{prefix}.selfServiceAllowed"},
            )
    return result


def max_amount_paise() -> int:
    """The configured upper bound of an activity amount."""
    item = get_item(
        "APP_CONFIG_TABLE", {"configType": "PAYMENT", "configId": "SETTINGS"}
    )
    value = ((item or {}).get("config") or {}).get("maxAmountPaise")
    return int(value) if value else DEFAULT_MAX_AMOUNT_PAISE


def _payments_by_activity(
    activities: Iterable[Dict[str, Any]],
) -> Dict[str, Optional[Dict[str, Any]]]:
    return {item.get("activityId"): item.get("payment") for item in activities or []}


def check_amount_limit(
    activities: List[Dict[str, Any]], previous: List[Dict[str, Any]]
) -> None:
    """New and changed payment amounts must not exceed the configured maximum.

    Unchanged amounts are not rechecked, so lowering the maximum never blocks an
    unrelated edit of a locked activity.
    """
    old = _payments_by_activity(previous)
    limit = None
    for index, activity in enumerate(activities):
        payment = activity.get("payment")
        if not payment or payment == old.get(activity.get("activityId")):
            continue
        limit = max_amount_paise() if limit is None else limit
        if payment.get("amountPaise", 0) > limit:
            raise ValidationError(
                f"amountPaise must be at most {limit}",
                {"field": f"activities[{index}].payment.amountPaise"},
            )


def check_payment_lock(
    existing: Dict[str, Any], activities: List[Dict[str, Any]]
) -> None:
    """Locked activities keep their ``payment`` block and cannot be removed."""
    old = _payments_by_activity(existing.get("activities") or [])
    new = _payments_by_activity(activities)
    changed = [
        activity_id
        for activity_id in existing.get("paymentLockedActivityIds") or []
        if activity_id not in new or new[activity_id] != old.get(activity_id)
    ]
    if changed:
        raise PaymentRuleError(
            "PAYMENT_LOCKED",
            "Payment orders exist: the payment settings of these activities cannot "
            "change and the activities cannot be removed.",
            {"activityIds": changed},
            status_code=409,
        )


def override_payment_field(body: Dict[str, Any]) -> Optional[str]:
    """The first payment field sent on an occurrence override, if any."""
    return next((name for name in OVERRIDE_PAYMENT_FIELDS if name in body), None)


def bootstrap_payment(activity: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What the apps need to offer payment for an activity."""
    if not requires_payment(activity):
        return None
    payment = activity["payment"]
    return {
        "amountPaise": payment.get("amountPaise"),
        "description": payment.get("description"),
    }
