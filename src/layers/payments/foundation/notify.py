"""Rider and administrator notifications, sent after the change is stored.

A notification problem never fails the payment.
"""

from typing import Any, Dict, List, Optional

import id_sequence
from logger import get_logger
from notification_service import notify

logger = get_logger(__name__)

PAYMENT_SUCCEEDED = "PAYMENT_SUCCEEDED"
PAYMENT_FAILED = "PAYMENT_FAILED"
PAYMENT_REVERSED = "PAYMENT_REVERSED"
PAYMENT_REQUESTED = "PAYMENT_REQUESTED"
PAYMENT_REQUEST_CANCELLED = "PAYMENT_REQUEST_CANCELLED"
PAYMENT_DUE_REMINDER = "PAYMENT_DUE_REMINDER"
PAYMENT_EXCEPTION_RAISED = "PAYMENT_EXCEPTION_RAISED"
REFUND_PROCESSED = "REFUND_PROCESSED"
REFUND_FAILED = "REFUND_FAILED"
BANK_UPLOAD_PROCESSED = "BANK_UPLOAD_PROCESSED"

Record = Dict[str, Any]


def _rupees(paise: int) -> str:
    return f"₹{paise // 100:,}.{paise % 100:02d}"


def _tour_name(tour_id: str) -> str:
    return (id_sequence.get_tour(tour_id) or {}).get("name") or tour_id


def _send(rule_id: str, order: Record, amount_paise: Any, **extra: Any) -> None:
    try:
        tour_id = order["tourId"]
        amount = int(amount_paise)
        context = {
            "tourId": tour_id,
            "tourName": _tour_name(tour_id),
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


def payment_requested(order: Record) -> None:
    """An organizer asks the participant to pay."""
    _send(PAYMENT_REQUESTED, order, order["amountPaise"])


def payment_request_cancelled(order: Record, reason: Optional[str]) -> None:
    """The participant no longer has to pay."""
    _send(PAYMENT_REQUEST_CANCELLED, order, order["amountPaise"], reason=reason or "")


def refund_processed(order: Record, refund: Record) -> None:
    """The money is on its way back to the rider."""
    amount = int(refund["amountPaise"])
    _send(
        REFUND_PROCESSED,
        order,
        amount,
        refundAmount=_rupees(amount),
        reason=refund.get("reason") or "",
    )


def refund_failed(order: Record, refund: Record) -> None:
    """A gateway refund did not go through; administrators can retry it."""
    amount = int(refund["amountPaise"])
    _send(
        REFUND_FAILED,
        order,
        amount,
        refundAmount=_rupees(amount),
        reason=refund.get("reason") or "",
    )


def bank_upload_processed(upload_id: str) -> None:
    """A bank statement was matched; it belongs to no tour."""
    # ``notify`` never raises.
    notify(BANK_UPLOAD_PROCESSED, context={"uploadId": upload_id}, actor="SYSTEM")


def exception_raised(case: Record) -> None:
    """A new case needs an organizer. ``case`` is its stored item."""
    try:
        tour_id = case.get("tourId")
        context = {
            "exceptionType": case["type"],
            "orderId": case.get("orderId") or "",
            # A settlement line can belong to no tour.
            "tourName": _tour_name(tour_id) if tour_id else "no tour",
        }
        if tour_id:
            context["tourId"] = tour_id
        notify(
            PAYMENT_EXCEPTION_RAISED, tour_id=tour_id, context=context, actor="SYSTEM"
        )
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.error(
            "Exception notification failed: exceptionId=%s error=%s",
            case.get("exceptionId"),
            type(error).__name__,
        )


def payments_due(tour_id: str, profile_ids: List[str], actor: str) -> None:
    """One reminder to every profile; ``notify`` never raises."""
    notify(
        PAYMENT_DUE_REMINDER,
        tour_id=tour_id,
        context={"tourId": tour_id, "tourName": _tour_name(tour_id)},
        audience_override=[f"PROFILE#{profile_id}" for profile_id in profile_ids],
        actor=actor,
    )
