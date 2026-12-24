"""Completion bridge: apply a provider's payment result to the order and the event.

Used for callbacks and status queries alike, and safe to repeat; offline payments
recorded by staff complete the same way. A success is written
in one transaction: attempt, order, activity record, applicant status, timeline,
references and any exception. The money has been taken, so a success is always
recorded, whatever happened to the order or the activity meanwhile.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

import event_engine
import event_schedule
from logger import get_logger
from models import utc_now_iso

from foundation import (
    bank_targets,
    exceptions,
    lookup,
    notify,
    records,
    store,
    timeline,
)
from foundation.models import (
    AttemptStatus,
    OfflineMethod,
    OrderFlag,
    OrderPurpose,
    OrderStatus,
)
from integration.models import GatewayPaymentEvent, GatewayPaymentStatus

logger = get_logger(__name__)

_TRIES = 3
_RECORD_METHOD = "PAYMENT"
_PAYABLE = {OrderStatus.OPEN.value, OrderStatus.IN_PROGRESS.value}
_RECORDED = {AttemptStatus.SUCCESS.value, AttemptStatus.REVERSED.value}
_FINISHED = {AttemptStatus.FAILED.value, AttemptStatus.EXPIRED.value}

Record = Dict[str, Any]


class Outcome(str, Enum):
    """What applying a result did."""

    APPLIED = "APPLIED"
    # Nothing to change: already applied, or the payment is still pending.
    UNCHANGED = "UNCHANGED"
    # Not applicable and not stored: unknown reference or wrong amount.
    REFUSED = "REFUSED"


@dataclass
class _Completion:
    """What a success adds to the attempt and order writes."""

    target: str
    flags: List[str]
    items: List[store.Operation] = field(default_factory=list)
    after_commit: Callable[[], None] = lambda: None


def apply_payment_event(provider: str, result: GatewayPaymentEvent) -> Outcome:
    """Apply a verified payment result of the provider."""
    reference = lookup.provider_order(provider, result.providerOrderRef)
    if not reference:
        logger.error(
            "Payment result for an unknown reference: provider=%s providerOrderRef=%r",
            provider,
            result.providerOrderRef,
        )
        return Outcome.REFUSED

    # A concurrent change fails a condition: read everything again and decide again.
    for _ in range(_TRIES):
        outcome = _apply(provider, reference, result)
        if outcome:
            return outcome
    raise store.state_changed()


def _apply(
    provider: str, reference: Record, result: GatewayPaymentEvent
) -> Optional[Outcome]:
    """One try; ``None`` when something changed while writing."""
    tour_id, order_id = reference["tourId"], reference["orderId"]
    found = records.load_records(tour_id, order_id) or {"attempts": []}
    attempt = next(
        (
            item
            for item in found["attempts"]
            if item["attemptId"] == reference["attemptId"]
        ),
        None,
    )
    if not attempt:
        logger.error(
            "Payment result without an attempt: orderId=%s attemptId=%s",
            order_id,
            reference["attemptId"],
        )
        return Outcome.REFUSED
    if result.status == GatewayPaymentStatus.PENDING:
        return Outcome.UNCHANGED
    if result.status == GatewayPaymentStatus.SUCCESS:
        return _succeed(provider, found["order"], attempt, result)
    latest = found["attempts"][-1]["attemptId"] == attempt["attemptId"]
    return _fail(found["order"], attempt, latest, result)


# ----------------------------------------------------------------------------
# Success
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class _Source:
    """How the money was received, as the activity record shows it."""

    method: str
    recorded_by: str
    # ``(today, (opensOn, closesOn)) -> late``
    is_late: Callable[[str, Tuple[str, str]], bool]


_ONLINE = _Source(
    method=_RECORD_METHOD,
    recorded_by=timeline.SYSTEM,
    is_late=lambda day, window: not event_schedule.is_within(day, window),
)


def _complete_activity(order: Record, attempt: Record, source: _Source) -> _Completion:
    """The record and applicant status of an order that is paid now."""
    tour_id, order_id = order["tourId"], order["orderId"]
    attempt_id = attempt["attemptId"]
    completion = _Completion(
        target=OrderStatus.PAID.value, flags=list(order.get("flags") or [])
    )

    def raise_case(kind: str, **details: Any) -> None:
        completion.items.append(
            exceptions.exception_op(
                kind,
                tour_id,
                order_id,
                attempt_id,
                {"attemptId": attempt_id, **details},
            )
        )

    context, error = event_engine.load_payment_record_context(tour_id, order)
    if error:
        # The activity cannot be read any more; the order is still paid.
        raise_case(exceptions.STATUS_NOT_APPLIED, recordWritten=False)
        return completion

    window = event_schedule.activity_window(context.occurrence, context.activity)
    late = source.is_late(event_engine.utc_today_iso(), window)
    built = event_engine.build_payment_completion_items(
        tour_id, context, order, source.method, source.recorded_by, late
    )
    if built.existing_record:
        completion.items.extend(built.items)
        completion.flags.append(OrderFlag.DUPLICATE.value)
        raise_case(
            exceptions.DUPLICATE_PAYMENT,
            recordId=built.existing_record.get("recordId"),
        )
        return completion

    completion.items.extend(built.items)
    completion.after_commit = built.after_commit
    if late:
        completion.flags.append(OrderFlag.LATE_COMPLETION.value)
        raise_case(exceptions.LATE_COMPLETION)
    if built.status_not_applied:
        raise_case(exceptions.STATUS_NOT_APPLIED, recordWritten=True)
    return completion


def _completion(order: Record, attempt: Record, source: _Source) -> _Completion:
    """What the success means for the order."""
    status = order["status"]
    if status in _PAYABLE:
        if order["purpose"] == OrderPurpose.ACTIVITY.value:
            return _complete_activity(order, attempt, source)
        return _Completion(
            target=OrderStatus.PAID.value, flags=list(order.get("flags") or [])
        )

    # The order keeps its status; the extra money is listed for a refund.
    if status == OrderStatus.PAID.value:
        flag, kind = OrderFlag.DUPLICATE.value, exceptions.DUPLICATE_PAYMENT
    else:
        flag, kind = OrderFlag.OVERPAID.value, exceptions.OVERPAYMENT
    return _Completion(
        target=status,
        flags=list(order.get("flags") or []) + [flag],
        items=[
            exceptions.exception_op(
                kind,
                order["tourId"],
                order["orderId"],
                attempt["attemptId"],
                {"attemptId": attempt["attemptId"]},
            )
        ],
    )


def _paid_order_op(
    order: Record, completion: _Completion, attempt: Record, paid_at: str
) -> store.Operation:
    """The order with the money of one more successful attempt."""
    paid = int(order.get("paidPaise") or 0)
    changes = {
        "status": completion.target,
        "paidPaise": paid + int(attempt["amountPaise"]),
        "flags": sorted(set(completion.flags)),
        "updatedAt": utc_now_iso(),
    }
    if completion.target == OrderStatus.PAID.value and not order.get("paidAt"):
        changes["paidAt"] = paid_at
    if completion.target == OrderStatus.PAID.value != order["status"]:
        changes["paidAttemptId"] = attempt["attemptId"]
    return {
        "Update": {
            "TableName": store.payment_table(order["tourId"]),
            "Key": {"orderId": order["orderId"], "sk": "ORDER"},
            "UpdateExpression": "SET "
            + ", ".join(f"#{name} = :{name}" for name in changes),
            # paidPaise changes with every success, so none is counted over another.
            "ConditionExpression": "#status = :expected AND #paidPaise = :read",
            "ExpressionAttributeNames": {f"#{name}": name for name in changes},
            "ExpressionAttributeValues": {
                **{f":{name}": value for name, value in changes.items()},
                ":expected": order["status"],
                ":read": paid,
            },
        }
    }


def _succeed(
    provider: str, order: Record, attempt: Record, result: GatewayPaymentEvent
) -> Optional[Outcome]:
    tour_id, order_id = order["tourId"], order["orderId"]
    attempt_id = attempt["attemptId"]
    if attempt["attemptStatus"] in _RECORDED:
        return Outcome.UNCHANGED
    if result.amountPaise != attempt["amountPaise"]:
        logger.error(
            "Payment amount differs: orderId=%s attemptId=%s expected=%s got=%s",
            order_id,
            attempt_id,
            attempt["amountPaise"],
            result.amountPaise,
        )
        return Outcome.REFUSED

    completion = _completion(order, attempt, _ONLINE)
    changes = {"attemptStatus": AttemptStatus.SUCCESS.value}
    references = []
    if result.providerTxnRef:
        changes["providerTxnRef"] = result.providerTxnRef
        references.append(
            lookup.provider_txn_op(
                provider, result.providerTxnRef, tour_id, order_id, attempt_id
            )
        )
    if result.utr:
        changes["utr"] = result.utr
        references.append(lookup.utr_op(result.utr, tour_id, order_id, attempt_id))
    if result.maskedVpa:
        changes["maskedVpa"] = result.maskedVpa

    written = store.try_commit(
        [
            records.attempt_update_op(
                tour_id,
                attempt,
                attempt["attemptStatus"],
                changes,
                remove=["failureCode"],
            ),
            _paid_order_op(order, completion, attempt, result.occurredAt),
            timeline.event_op(
                tour_id,
                order_id,
                timeline.PAYMENT_SUCCEEDED,
                timeline.GATEWAY,
                order["status"],
                completion.target,
                {"attemptId": attempt_id},
            ),
            lookup.unwatch_attempt_op(attempt_id),
            lookup.await_settlement_op(
                tour_id, order_id, attempt_id, result.occurredAt
            ),
            *_request_paid_ops(order, completion),
            *references,
            *completion.items,
        ]
    )
    if not written:
        return None

    _announce(order, {**attempt, **changes, "paidAt": result.occurredAt}, completion)
    return Outcome.APPLIED


def _request_paid_ops(order: Record, completion: _Completion) -> List[store.Operation]:
    """A paid request no longer needs to be expired."""
    paid_request = (
        order["purpose"] == OrderPurpose.REQUEST.value
        and completion.target == OrderStatus.PAID.value
    )
    return [lookup.unwatch_expiry_op(order["orderId"])] if paid_request else []


def _announce(order: Record, attempt: Record, completion: _Completion) -> None:
    """Notifications of a stored success. They never fail the payment."""
    try:
        completion.after_commit()
    except Exception as error:  # pylint: disable=broad-exception-caught
        # The payment is stored; a notification problem must not fail it.
        logger.error(
            "Event notification failed: orderId=%s error=%s",
            order["orderId"],
            type(error).__name__,
        )
    exceptions.announce(completion.items)
    notify.payment_succeeded(order, attempt)


# ----------------------------------------------------------------------------
# Offline success
# ----------------------------------------------------------------------------


def apply_offline_payment(order: Record, attempt: Record, actor: str) -> bool:
    """Complete an ``OPEN`` order with a new, successful offline ``attempt``.

    ``False`` when something changed while writing: nothing is stored.
    """
    tour_id, order_id = order["tourId"], order["orderId"]
    attempt_id = attempt["attemptId"]
    # Staff record also before the window opens, so only a later day is late.
    source = _Source("MANUAL", actor, lambda day, window: day > window[1])
    completion = _completion(order, attempt, source)
    paid_at = utc_now_iso()
    references = []
    if attempt.get("utr"):
        references.append(lookup.utr_op(attempt["utr"], tour_id, order_id, attempt_id))
    # A bank statement line can later confirm a transfer.
    if attempt["offlineMethod"] == OfflineMethod.BANK_TRANSFER.value:
        references.append(bank_targets.offline_op(tour_id, attempt))

    written = store.try_commit(
        [
            {"Put": {"TableName": store.payment_table(tour_id), "Item": attempt}},
            _paid_order_op(order, completion, attempt, paid_at),
            timeline.event_op(
                tour_id,
                order_id,
                timeline.PAYMENT_SUCCEEDED,
                actor,
                order["status"],
                completion.target,
                {"attemptId": attempt_id, "offlineMethod": attempt["offlineMethod"]},
            ),
            *_request_paid_ops(order, completion),
            *references,
            *completion.items,
        ]
    )
    if written:
        _announce(order, {**attempt, "paidAt": paid_at}, completion)
    return written


# ----------------------------------------------------------------------------
# Failure
# ----------------------------------------------------------------------------


def _fail(
    order: Record, attempt: Record, latest: bool, result: GatewayPaymentEvent
) -> Optional[Outcome]:
    """``FAILED`` or ``EXPIRED``: end the attempt and reopen its order."""
    tour_id, order_id = order["tourId"], order["orderId"]
    attempt_id = attempt["attemptId"]
    current = attempt["attemptStatus"]
    unwatch = lookup.unwatch_attempt_op(attempt_id)
    if current in _RECORDED:
        return Outcome.UNCHANGED
    if current in _FINISHED:
        # A final answer for an attempt that was given up while still pending.
        store.commit([unwatch])
        return Outcome.UNCHANGED

    status = AttemptStatus(result.status.value)
    if current == AttemptStatus.UNKNOWN.value:
        status = AttemptStatus.FAILED
    changes = {"attemptStatus": status.value}
    if result.failureCode:
        changes["failureCode"] = result.failureCode.value
    operations = [
        records.attempt_update_op(tour_id, attempt, current, changes),
        unwatch,
    ]

    active = latest and order["status"] == OrderStatus.IN_PROGRESS.value
    from_status = to_status = None
    if active:
        move, target = records.end_in_progress_op(order)
        from_status = OrderStatus.IN_PROGRESS.value
        to_status = target.value
        operations.append(move)
    details = {"attemptId": attempt_id}
    if result.failureCode:
        details["failureCode"] = result.failureCode.value
    operations.append(
        timeline.event_op(
            tour_id,
            order_id,
            (
                timeline.ATTEMPT_EXPIRED
                if status == AttemptStatus.EXPIRED
                else timeline.ATTEMPT_FAILED
            ),
            timeline.GATEWAY,
            from_status,
            to_status,
            details,
        )
    )
    if not store.try_commit(operations):
        return None
    if active:
        notify.payment_failed(order, attempt)
    return Outcome.APPLIED
