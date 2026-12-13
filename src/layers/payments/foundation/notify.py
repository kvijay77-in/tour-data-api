"""Rider notifications of a payment, sent after the change is stored.

A notification problem never fails the payment.
"""

from typing import Any, Dict

import id_sequence
from logger import get_logger
from notification_service import notify

logger = get_logger(__name__)

PAYMENT_SUCCEEDED = "PAYMENT_SUCCEEDED"
PAYMENT_FAILED = "PAYMENT_FAILED"

Record = Dict[str, Any]


def _rupees(paise: int) -> str:
    return f"₹{paise // 100:,}.{paise % 100:02d}"


def _send(rule_id: str, order: Record, attempt: Record, **extra: Any) -> None:
    try:
        tour_id = order["tourId"]
        tour = id_sequence.get_tour(tour_id) or {}
        amount = int(attempt["amountPaise"])
        context = {
            "tourId": tour_id,
            "tourName": tour.get("name") or tour_id,
            "orderId": order["orderId"],
            "profileId": order["profileId"],
            "title": order.get("title") or "",
            "amountPaise": amount,
            "amount": _rupees(amount),
            **extra,
        }
        notify(rule_id, tour_id=tour_id, context=context, actor="SYSTEM")
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.error(
            "Payment notification failed: ruleId=%s orderId=%s error=%s",
            rule_id,
            order.get("orderId"),
            type(error).__name__,
        )


def payment_succeeded(order: Record, attempt: Record) -> None:
    """``attempt`` as stored after the success."""
    _send(
        PAYMENT_SUCCEEDED,
        order,
        attempt,
        utr=attempt.get("utr") or "",
        maskedVpa=attempt.get("maskedVpa") or "",
        paidAt=attempt.get("paidAt") or "",
    )


def payment_failed(order: Record, attempt: Record) -> None:
    """The rider's payment in progress did not go through."""
    _send(PAYMENT_FAILED, order, attempt)
