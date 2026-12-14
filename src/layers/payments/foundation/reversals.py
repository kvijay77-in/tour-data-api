"""Bank reversals and disputes reported by a gateway.

Every one is recorded and raised to the organizers. A reversal, or a lost dispute, takes
the money off the order. The activity record and the applicant status never change.
"""

import hashlib
from typing import Any, Dict, List, Optional, Tuple

from logger import get_logger
from models import utc_now_iso

from foundation import exceptions, lookup, notify, records, store, timeline
from foundation.event_bridge import Outcome
from foundation.models import AttemptStatus, OrderStatus, PaymentReversal
from integration.models import GatewayReversalEvent, ReversalStatus

logger = get_logger(__name__)

_TRIES = 3
_TAKEN = {ReversalStatus.LOST, ReversalStatus.REVERSED}

Record = Dict[str, Any]


def _reversal_id(provider: str, provider_reversal_ref: str) -> str:
    """The same for every change of one reversal or dispute."""
    text = f"{provider}#{provider_reversal_ref}"
    return f"rev_{hashlib.sha256(text.encode()).hexdigest()[:26]}"


def apply_reversal_event(provider: str, event: GatewayReversalEvent) -> Outcome:
    """Apply a verified reversal or dispute, from a callback or a settlement."""
    reference = lookup.provider_order(provider, event.providerOrderRef)
    if not reference:
        logger.error(
            "Reversal for an unknown reference: provider=%s providerOrderRef=%r",
            provider,
            event.providerOrderRef,
        )
        return Outcome.REFUSED

    # A concurrent change fails a condition: read everything again and decide again.
    for _ in range(_TRIES):
        outcome = _apply(provider, reference, event)
        if outcome:
            return outcome
    raise store.state_changed()


def _take_back(
    order: Record, attempts: List[Record], attempt: Record, amount: int
) -> Tuple[List[store.Operation], str, str]:
    """``(writes, old order status, new order status)`` of money that is gone."""
    tour_id, order_id = order["tourId"], order["orderId"]
    attempt_id = attempt["attemptId"]
    others = [
        other["attemptId"]
        for other in attempts
        if other["attemptStatus"] == AttemptStatus.SUCCESS.value
        and other["attemptId"] != attempt_id
    ]
    paid = int(order.get("paidPaise") or 0)
    current = order["status"]
    target = current
    changes = {"paidPaise": paid - amount, "updatedAt": utc_now_iso()}
    # Another successful payment (a duplicate) still covers the order.
    if current == OrderStatus.PAID.value and not others:
        target = OrderStatus.REVERSED.value
    elif others and order.get("paidAttemptId") == attempt_id:
        changes["paidAttemptId"] = others[0]
    changes["status"] = target
    update_order = {
        "Update": {
            "TableName": store.payment_table(tour_id),
            "Key": {"orderId": order_id, "sk": "ORDER"},
            "UpdateExpression": "SET "
            + ", ".join(f"#{name} = :{name}" for name in changes),
            "ConditionExpression": "#status = :expected AND #paidPaise = :read",
            "ExpressionAttributeNames": {f"#{name}": name for name in changes},
            "ExpressionAttributeValues": {
                **{f":{name}": value for name, value in changes.items()},
                ":expected": current,
                ":read": paid,
            },
        }
    }
    update_attempt = records.attempt_update_op(
        tour_id,
        attempt,
        AttemptStatus.SUCCESS.value,
        {"attemptStatus": AttemptStatus.REVERSED.value},
    )
    return [update_attempt, update_order], current, target


def _apply(
    provider: str, reference: Record, event: GatewayReversalEvent
) -> Optional[Outcome]:
    """One try; ``None`` when something changed while writing."""
    tour_id, order_id = reference["tourId"], reference["orderId"]
    found = records.load_records(tour_id, order_id) or {"attempts": []}
    attempt = next(
        (a for a in found["attempts"] if a["attemptId"] == reference["attemptId"]),
        None,
    )
    if not attempt:
        logger.error(
            "Reversal without an attempt: orderId=%s attemptId=%s",
            order_id,
            reference["attemptId"],
        )
        return Outcome.REFUSED
    if attempt["attemptStatus"] not in (
        AttemptStatus.SUCCESS.value,
        AttemptStatus.REVERSED.value,
    ):
        # The success has not arrived yet: fail, so the reversal is sent again.
        raise store.state_changed()
    if event.amountPaise > attempt["amountPaise"]:
        logger.error(
            "Reversal exceeds the payment: orderId=%s attemptId=%s paid=%s got=%s",
            order_id,
            attempt["attemptId"],
            attempt["amountPaise"],
            event.amountPaise,
        )
        return Outcome.REFUSED

    reversal_id = _reversal_id(provider, event.providerReversalRef)
    stored = next(
        (r for r in found["reversals"] if r["reversalId"] == reversal_id), None
    )
    # Only an open dispute changes, and only to its outcome.
    if stored and (
        stored["reversalStatus"] != ReversalStatus.OPEN.value
        or event.status == ReversalStatus.OPEN
    ):
        return Outcome.UNCHANGED

    order = found["order"]
    details = {"reversalId": reversal_id, "attemptId": attempt["attemptId"]}
    if stored:
        operations = [
            records.reversal_update_op(
                tour_id,
                stored,
                ReversalStatus.OPEN.value,
                {
                    "reversalStatus": event.status.value,
                    "amountPaise": event.amountPaise,
                    "occurredAt": event.occurredAt,
                },
            )
        ]
    else:
        item = PaymentReversal(
            reversalId=reversal_id,
            orderId=order_id,
            attemptId=attempt["attemptId"],
            type=event.type,
            amountPaise=event.amountPaise,
            occurredAt=event.occurredAt,
            status=event.status,
        ).to_item()
        operations = [
            {
                "Put": {
                    "TableName": store.payment_table(tour_id),
                    "Item": item,
                    "ConditionExpression": "attribute_not_exists(orderId)",
                }
            },
            # ``REVERSAL`` or ``DISPUTE``.
            exceptions.exception_op(
                event.type.value, tour_id, order_id, reversal_id, details
            ),
        ]

    takes = (
        event.status in _TAKEN
        and attempt["attemptStatus"] == AttemptStatus.SUCCESS.value
    )
    from_status = to_status = None
    if takes:
        writes, from_status, to_status = _take_back(
            order, found["attempts"], attempt, event.amountPaise
        )
        operations.extend(writes)
    operations.append(
        timeline.event_op(
            tour_id,
            order_id,
            timeline.REVERSAL_RECORDED,
            timeline.GATEWAY,
            from_status,
            to_status,
            {**details, "type": event.type.value, "status": event.status.value},
        )
    )
    if not store.try_commit(operations):
        return None
    # Money taken back has its own alert; otherwise a new case is announced.
    if takes:
        notify.payment_reversed(order, event.amountPaise)
    else:
        exceptions.announce(operations)
    return Outcome.APPLIED
