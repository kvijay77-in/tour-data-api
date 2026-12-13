"""Response shapes of orders and sessions (API reference, Payments shared shapes).

Only listed fields leave the API, so new stored attributes are never exposed by accident.
``records`` is what ``orders.load_records`` returns.
"""

from typing import Any, Dict, Optional

from foundation.models import AttemptStatus, OrderStatus

ORDER_FIELDS = (
    "orderId",
    "purpose",
    "tourId",
    "participantType",
    "participantId",
    "eventId",
    "occurrenceId",
    "activityId",
    "activityKey",
    "title",
    "notes",
    "amountPaise",
    "currency",
    "status",
    "paidPaise",
    "refundedPaise",
    "flags",
    "expiresAt",
    "paidAt",
    "createdAt",
    "updatedAt",
)
ATTEMPT_FIELDS = (
    "attemptId",
    "channel",
    "status",
    "provider",
    "mode",
    "utr",
    "maskedVpa",
    "failureCode",
    "offlineMethod",
    "offlineReference",
    "paidOn",
    "createdAt",
)
REFUND_FIELDS = (
    "refundId",
    "attemptId",
    "amountPaise",
    "status",
    "mode",
    "createdAt",
)
_PAYING = {AttemptStatus.SUCCESS.value, AttemptStatus.REVERSED.value}


def _pick(record: Dict[str, Any], fields) -> Dict[str, Any]:
    return {field: record.get(field) for field in fields}


def _display_status(order: Dict[str, Any]) -> str:
    """Derived, never stored."""
    refunded = order.get("refundedPaise") or 0
    if order["status"] != OrderStatus.PAID.value or not refunded:
        return order["status"]
    return "REFUNDED" if refunded >= order.get("paidPaise", 0) else "PARTLY_REFUNDED"


def _latest_attempt(records: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The paying attempt once the order is paid, otherwise the newest one."""
    attempts = records["attempts"]
    if records["order"]["status"] in (
        OrderStatus.PAID.value,
        OrderStatus.REVERSED.value,
    ):
        paying = [a for a in attempts if a["attemptStatus"] in _PAYING]
        attempts = paying[:1] or attempts
    if not attempts:
        return None
    latest = attempts[-1]
    return _pick({**latest, "status": latest["attemptStatus"]}, ATTEMPT_FIELDS)


def rider_order(records: Dict[str, Any]) -> Dict[str, Any]:
    """An order as its rider sees it: no profile, staff actors or timeline."""
    order = records["order"]
    view = _pick(order, ORDER_FIELDS)
    view["flags"] = order.get("flags") or []
    view["displayStatus"] = _display_status(order)
    view["latestAttempt"] = _latest_attempt(records)
    view["refunds"] = [
        _pick({**refund, "status": refund["refundStatus"]}, REFUND_FIELDS)
        for refund in records["refunds"]
    ]
    return view


def session(attempt: Dict[str, Any]) -> Dict[str, Any]:
    """What the app needs to launch a pending attempt."""
    return {
        "attemptId": attempt["attemptId"],
        "provider": attempt["provider"],
        "mode": attempt["mode"],
        "expiresAt": attempt["expiresAt"],
        "payload": attempt["sessionPayload"],
    }
