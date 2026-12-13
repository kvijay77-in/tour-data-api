"""Gateway events of the mock's stored payment and refund records.

An event ID is built from the reference and the status, so the same change sent twice is
recognised as a replay.
"""

from datetime import datetime
from typing import Any, Dict

from gateway.mock import state
from integration.models import (
    FailureCode,
    GatewayPaymentEvent,
    GatewayPaymentStatus,
    GatewayRefundEvent,
    GatewayRefundStatus,
    GatewayReversalEvent,
    ReversalStatus,
    ReversalType,
)

Record = Dict[str, Any]


def current_status(record: Record, now: datetime) -> str:
    """A ``PENDING`` payment with a ``succeedsAt`` has succeeded once that time passes."""
    due = record.get("succeedsAt")
    if (
        record["status"] == GatewayPaymentStatus.PENDING
        and due
        and due <= state.iso(now)
    ):
        return GatewayPaymentStatus.SUCCESS.value
    return record["status"]


def payment_event(record: Record, now: datetime) -> GatewayPaymentEvent:
    """State of a payment record."""
    status = GatewayPaymentStatus(current_status(record, now))
    ref = record["providerOrderRef"]
    success = status == GatewayPaymentStatus.SUCCESS
    return GatewayPaymentEvent(
        providerEventId=f"mock_evt_{ref}_{status.value}",
        providerOrderRef=ref,
        status=status,
        amountPaise=record["amountPaise"],
        occurredAt=record["succeedsAt"] if success else record["occurredAt"],
        providerTxnRef=record["providerTxnRef"] if success else None,
        utr=record["utr"] if success else None,
        maskedVpa=record["maskedVpa"] if success else None,
        failureCode=record.get("failureCode"),
    )


def reversal_event(record: Record, now: datetime) -> GatewayReversalEvent:
    """The bank takes a successful payment back."""
    ref = record["providerOrderRef"]
    return GatewayReversalEvent(
        providerEventId=f"mock_evt_{ref}_REVERSAL",
        providerReversalRef=f"mock_rev_{ref}",
        providerOrderRef=ref,
        type=ReversalType.REVERSAL,
        status=ReversalStatus.REVERSED,
        amountPaise=record["amountPaise"],
        occurredAt=state.iso(now),
        providerTxnRef=record["providerTxnRef"],
    )


def refund_event(record: Record, now: datetime) -> GatewayRefundEvent:
    """State of a refund record: ``PENDING`` until ``resolvesAt``."""
    if state.iso(now) < record["resolvesAt"]:
        status = GatewayRefundStatus.PENDING
    elif record["fails"]:
        status = GatewayRefundStatus.FAILED
    else:
        status = GatewayRefundStatus.SUCCESS
    ref = record["providerRefundRef"]
    return GatewayRefundEvent(
        providerEventId=f"mock_evt_{ref}_{status.value}",
        providerRefundRef=ref,
        providerOrderRef=record["providerOrderRef"],
        status=status,
        amountPaise=record["amountPaise"],
        occurredAt=record["resolvesAt" if status != "PENDING" else "createdAt"],
        failureCode=(
            FailureCode.GATEWAY_ERROR if status == GatewayRefundStatus.FAILED else None
        ),
    )
