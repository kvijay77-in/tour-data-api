"""Rider and administrator notifications, sent after the change is stored.

A notification problem never fails the payment.
"""

from typing import Any, Dict

import id_sequence
from logger import get_logger
from notification_service import notify

logger = get_logger(__name__)

PAYMENT_SUCCEEDED = "PAYMENT_SUCCEEDED"
PAYMENT_FAILED = "PAYMENT_FAILED"
PAYMENT_REVERSED = "PAYMENT_REVERSED"
REFUND_PROCESSED = "REFUND_PROCESSED"
REFUND_FAILED = "REFUND_FAILED"
BANK_UPLOAD_PROCESSED = "BANK_UPLOAD_PROCESSED"

Record = Dict[str, Any]


def _rupees(paise: int) -> str:
    return f"₹{paise // 100:,}.{paise % 100:02d}"


def _send(rule_id: str, order: Record, amount_paise: Any, **extra: Any) -> None:
    try:
        tour_id = order["tourId"]
        tour = id_sequence.get_tour(tour_id) or {}
        amount = int(amount_paise)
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
        attempt["amountPaise"],
        utr=attempt.get("utr") or "",
        maskedVpa=attempt.get("maskedVpa") or "",
        paidAt=attempt.get("paidAt") or "",
    )


def payment_failed(order: Record, attempt: Record) -> None:
    """The rider's payment in progress did not go through."""
    _send(PAYMENT_FAILED, order, attempt["amountPaise"])


def payment_reversed(order: Record, amount_paise: int) -> None:
    """The bank or a lost dispute took money back."""
    _send(PAYMENT_REVERSED, order, amount_paise)


def refund_processed(order: Record, refund: Record) -> None:
    """The money is on its way back to the rider."""
    amount = int(refund["amountPaise"])
    _send(REFUND_PROCESSED, order, amount, refundAmount=_rupees(amount))


def refund_failed(order: Record, refund: Record) -> None:
    """A gateway refund did not go through; administrators can retry it."""
    amount = int(refund["amountPaise"])
    _send(REFUND_FAILED, order, amount, refundAmount=_rupees(amount))


def bank_upload_processed(upload_id: str) -> None:
    """A bank statement was matched; it belongs to no tour."""
    # ``notify`` never raises.
    notify(BANK_UPLOAD_PROCESSED, context={"uploadId": upload_id}, actor="SYSTEM")
