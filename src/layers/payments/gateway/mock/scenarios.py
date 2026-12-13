"""The outcomes a tester can choose for a mock payment.

``apply`` is pure: it returns the payment record after the outcome and the events to send
as callbacks, in order.
"""

from datetime import datetime, timedelta
from enum import Enum
from typing import List, Tuple

from gateway.mock import events, state
from integration.models import FailureCode, GatewayEvent, GatewayPaymentStatus


class Outcome(str, Enum):
    """What the simulate endpoint can make happen."""

    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"
    PENDING = "PENDING"
    CANCEL = "CANCEL"
    TIMEOUT = "TIMEOUT"
    DROP_CALLBACK = "DROP_CALLBACK"
    DUPLICATE_SUCCESS = "DUPLICATE_SUCCESS"
    LATE_SUCCESS = "LATE_SUCCESS"
    REVERSAL = "REVERSAL"
    REFUND_FAIL = "REFUND_FAIL"


_UNSUCCESSFUL = {
    Outcome.FAILURE: (GatewayPaymentStatus.FAILED, FailureCode.DECLINED),
    Outcome.CANCEL: (GatewayPaymentStatus.FAILED, FailureCode.USER_CANCELLED),
    Outcome.TIMEOUT: (GatewayPaymentStatus.EXPIRED, FailureCode.TIMEOUT),
}


def _without(record: events.Record, *names: str) -> events.Record:
    return {key: value for key, value in record.items() if key not in names}


def apply(
    outcome: Outcome, record: events.Record, now: datetime, pending_seconds: int
) -> Tuple[events.Record, List[GatewayEvent]]:
    """``PENDING`` sends nothing and succeeds after ``pending_seconds``."""
    if outcome == Outcome.REFUND_FAIL:
        # Only a later gateway refund of this payment is affected.
        return {**record, "refundFails": True}, []

    if outcome in _UNSUCCESSFUL:
        status, failure = _UNSUCCESSFUL[outcome]
        failed = {
            **_without(record, "succeedsAt"),
            "status": status.value,
            "failureCode": failure.value,
            "occurredAt": state.iso(now),
        }
        return failed, [events.payment_event(failed, now)]

    if outcome == Outcome.PENDING:
        pending = {
            **_without(record, "failureCode"),
            "status": GatewayPaymentStatus.PENDING.value,
            "occurredAt": state.iso(now),
            "succeedsAt": state.iso(now + timedelta(seconds=pending_seconds)),
        }
        return pending, []

    # Every other outcome is a successful payment; repeating it keeps the first time.
    paid = record
    if record["status"] != GatewayPaymentStatus.SUCCESS:
        paid = {
            **_without(record, "failureCode"),
            "status": GatewayPaymentStatus.SUCCESS.value,
            "occurredAt": state.iso(now),
            "succeedsAt": state.iso(now),
        }
    success = events.payment_event(paid, now)

    if outcome == Outcome.DROP_CALLBACK:
        return paid, []
    if outcome == Outcome.DUPLICATE_SUCCESS:
        return paid, [success, success]
    if outcome == Outcome.LATE_SUCCESS:
        # The provider first gives the payment up, then reports that it went through.
        given_up = {
            **paid,
            "status": GatewayPaymentStatus.EXPIRED.value,
            "failureCode": FailureCode.TIMEOUT.value,
        }
        return paid, [events.payment_event(given_up, now), success]
    if outcome == Outcome.REVERSAL:
        return paid, [success, events.reversal_event(paid, now)]
    return paid, [success]
