"""Cases that need an organizer (``EXCEPTION#`` items of ``PaymentReconciliation``).

An ID is derived from the type and the subject, so a case is raised only once.
"""

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from dynamodb_utils import query_items, shared_table_name
from models import utc_now_iso

from foundation.lookup import RETENTION
from foundation.store import Operation

DUPLICATE_PAYMENT = "DUPLICATE_PAYMENT"
OVERPAYMENT = "OVERPAYMENT"
LATE_COMPLETION = "LATE_COMPLETION"
STATUS_NOT_APPLIED = "STATUS_NOT_APPLIED"

OPEN = "OPEN"


def open_count(tour_id: str) -> int:
    """The tour's exceptions that still need an organizer."""
    found = query_items(
        "PAYMENT_RECONCILIATION_TABLE",
        key_condition_expression="gsi1pk = :open",
        expression_values={":open": f"EXCEPTION#{OPEN}", ":tourId": tour_id},
        index_name="TypeStatusIndex",
        filter_expression="tourId = :tourId",
    )
    return len(found)


def exception_id(kind: str, tour_id: str, order_id: str, subject: str) -> str:
    """``exc_<hash>`` of the case."""
    text = f"{kind}#{tour_id}#{order_id}#{subject}"
    return f"exc_{hashlib.sha256(text.encode()).hexdigest()[:26]}"


def exception_op(
    kind: str,
    tour_id: str,
    order_id: str,
    subject: str,
    details: Optional[Dict[str, Any]] = None,
) -> Operation:
    """The write of a new open exception, for the caller's transaction.

    ``subject`` is what the case is about, such as an attempt ID. ``details``
    carries identifiers and normalised codes only.
    """
    identifier = exception_id(kind, tour_id, order_id, subject)
    now = utc_now_iso()
    return {
        "Put": {
            "TableName": shared_table_name("PAYMENT_RECONCILIATION_TABLE"),
            "Item": {
                "pk": f"EXCEPTION#{identifier}",
                "sk": "META",
                "gsi1pk": f"EXCEPTION#{OPEN}",
                "gsi1sk": now,
                "exceptionId": identifier,
                "type": kind,
                "status": OPEN,
                "tourId": tour_id,
                "orderId": order_id,
                "details": details or {},
                "createdAt": now,
                "expiresAt": _expires_at(),
            },
            "ConditionExpression": "attribute_not_exists(pk)",
        }
    }


def _expires_at() -> int:
    return int((datetime.now(timezone.utc) + RETENTION).timestamp())
