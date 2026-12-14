"""Append-only timeline of an order (``EVT#`` items).

``details`` carries identifiers and normalised codes only: no secrets and no personal
data.
"""

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from foundation.models import PaymentEvent
from foundation.store import Operation, payment_table

SYSTEM = "SYSTEM"
GATEWAY = "GATEWAY"

ORDER_CREATED = "ORDER_CREATED"
ATTEMPT_CREATED = "ATTEMPT_CREATED"
ATTEMPT_PENDING = "ATTEMPT_PENDING"
ATTEMPT_FAILED = "ATTEMPT_FAILED"
ATTEMPT_EXPIRED = "ATTEMPT_EXPIRED"
ATTEMPT_RELEASED = "ATTEMPT_RELEASED"
ATTEMPT_UNKNOWN = "ATTEMPT_UNKNOWN"
ORDER_EXPIRED = "ORDER_EXPIRED"
PAYMENT_SUCCEEDED = "PAYMENT_SUCCEEDED"
REQUEST_CANCELLED = "REQUEST_CANCELLED"
REFUND_REQUESTED = "REFUND_REQUESTED"
REFUND_PENDING = "REFUND_PENDING"
REFUND_SUCCEEDED = "REFUND_SUCCEEDED"
REFUND_FAILED = "REFUND_FAILED"
REVERSAL_RECORDED = "REVERSAL_RECORDED"


def event_op(
    tour_id: str,
    order_id: str,
    event_type: str,
    actor: str,
    from_status: Optional[str] = None,
    to_status: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> Operation:
    """The write of one timeline entry, for the caller's transaction.

    ``from_status``/``to_status`` are order statuses.
    """
    now = datetime.now(timezone.utc)
    entry = PaymentEvent(
        orderId=order_id,
        type=event_type,
        actor=actor,
        # Keeps entries written within the same second in order and apart.
        seq=now.microsecond // 100,
        fromStatus=from_status,
        toStatus=to_status,
        details=details,
        at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    return {"Put": {"TableName": payment_table(tour_id), "Item": entry.to_item()}}
