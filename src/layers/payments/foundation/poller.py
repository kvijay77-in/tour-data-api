"""The status poller: payments and refunds whose callback did not arrive, and the
expiry of payment requests.

It works through the ``WATCH#`` items that are due. A result of the provider is applied
by the same functions as a callback's. Without a final answer the item is checked again
with growing delays; after ``pollLimitHours`` an organizer takes over.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from logger import get_logger
from models import utc_now_iso

from foundation import (
    attempts,
    callbacks,
    exceptions,
    jobs,
    lookup,
    metrics,
    records,
    refunds,
    settings,
    store,
    timeline,
)
from foundation.event_bridge import Outcome
from foundation.models import AttemptStatus, OrderStatus, RefundStatus
from integration.models import GatewayPaymentStatus, GatewayRefundStatus
from integration.registry import adapter_for

logger = get_logger(__name__)

JOB = "POLLER"
# The function's timeout: a run cannot hold the lock longer.
LEASE_SECONDS = 300
# More due items wait for the next run.
MAX_ITEMS = 100
BACKLOG_MINUTES = 30
# Longer than the refund functions' timeout: a request still unsent was abandoned.
SEND_GRACE_SECONDS = 60

_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# An expired session is watched on, because the provider has not given a final answer.
_UNANSWERED = {AttemptStatus.PENDING.value, AttemptStatus.EXPIRED.value}
_PAYABLE = {OrderStatus.OPEN.value, OrderStatus.IN_PROGRESS.value}

Record = Dict[str, Any]
Work = Dict[str, Record]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _time(value: str) -> datetime:
    return datetime.strptime(value, _TIME_FORMAT).replace(tzinfo=timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.strftime(_TIME_FORMAT)


def _deadline(started_at: str, config: Record) -> datetime:
    """When the provider's answer is no longer waited for."""
    return _time(started_at) + timedelta(hours=config["pollLimitHours"])


def _check_again(item: Record, config: Record, deadline: datetime) -> None:
    """Schedule the next check with the backoff, and no later than the deadline."""
    checks = int(item.get("checks") or 0) + 1
    backoff = config["pollBackoffMinutes"]
    due = _now() + timedelta(minutes=backoff[min(checks, len(backoff) - 1)])
    lookup.reschedule(item["refKey"], _iso(min(due, deadline)), checks)


def _log_failure(message: str, item: Record, error: Exception) -> None:
    logger.error(
        "%s: tourId=%s orderId=%s refKey=%s error=%s",
        message,
        item.get("tourId"),
        item.get("orderId"),
        item["refKey"],
        type(error).__name__,
    )


# ----------------------------------------------------------------------------
# Attempts
# ----------------------------------------------------------------------------


def _give_up(found: Dict[str, Any], attempt: Record) -> None:
    """``UNKNOWN``: stop asking, free the order and raise the case."""
    order = found["order"]
    tour_id, order_id = order["tourId"], order["orderId"]
    attempt_id = attempt["attemptId"]
    operations = [
        records.attempt_update_op(
            tour_id,
            attempt,
            attempt["attemptStatus"],
            {"attemptStatus": AttemptStatus.UNKNOWN.value},
        ),
        lookup.unwatch_attempt_op(attempt_id),
        exceptions.exception_op(
            exceptions.UNKNOWN_ATTEMPT,
            tour_id,
            order_id,
            attempt_id,
            {"attemptId": attempt_id},
        ),
    ]
    from_status = to_status = None
    latest = found["attempts"][-1]["attemptId"] == attempt_id
    if latest and order["status"] == OrderStatus.IN_PROGRESS.value:
        move, target = records.end_in_progress_op(order)
        from_status, to_status = OrderStatus.IN_PROGRESS.value, target.value
        operations.append(move)
    operations.append(
        timeline.event_op(
            tour_id,
            order_id,
            timeline.ATTEMPT_UNKNOWN,
            timeline.SYSTEM,
            from_status,
            to_status,
            {"attemptId": attempt_id},
        )
    )
    # A change since the read leaves the item due, and the next run decides again.
    if store.try_commit(operations):
        exceptions.announce(operations)


def _check_attempt(item: Record, config: Record) -> None:
    found = records.load_records(item["tourId"], item["orderId"])
    attempt = next(
        (
            entry
            for entry in (found or {}).get("attempts", [])
            if entry["attemptId"] == item["attemptId"]
        ),
        None,
    )
    if not attempt or attempt["attemptStatus"] not in _UNANSWERED:
        lookup.remove_work(item["refKey"])
        return

    provider = attempt["provider"]
    status = None
    try:
        result = adapter_for(provider).query_payment(attempt["providerOrderRef"])
        status = result.status
        if status != GatewayPaymentStatus.PENDING:
            outcome = callbacks.apply_payment_event(provider, result)
            if outcome != Outcome.REFUSED:
                lookup.remove_work(item["refKey"])
                return
    except Exception as error:  # pylint: disable=broad-exception-caught
        # No answer is no result: ask again later.
        _log_failure("Payment status check failed", item, error)

    deadline = _deadline(attempt["createdAt"], config)
    if _now() >= deadline:
        _give_up(found, attempt)
        return
    order = found["order"]
    if (
        status == GatewayPaymentStatus.PENDING
        and attempt["attemptStatus"] == AttemptStatus.PENDING.value
        and order["status"] == OrderStatus.IN_PROGRESS.value
        and found["attempts"][-1]["attemptId"] == attempt["attemptId"]
        and attempt["expiresAt"] <= utc_now_iso()
    ):
        attempts.expire_session(order, attempt)
    _check_again(item, config, deadline)


# ----------------------------------------------------------------------------
# Refunds
# ----------------------------------------------------------------------------


def _check_refund(item: Record, config: Record) -> None:
    tour_id, order_id = item["tourId"], item["orderId"]
    refund = records.get_record(tour_id, order_id, f"REFUND#{item['refundId']}")
    status = refund["refundStatus"] if refund else None

    if status == RefundStatus.REQUESTED.value:
        if _now() - _time(refund["updatedAt"]) < timedelta(seconds=SEND_GRACE_SECONDS):
            _check_again(item, config, _deadline(refund["updatedAt"], config))
        else:
            refunds.abandon(tour_id, refund)
        return
    if status != RefundStatus.PENDING.value:
        lookup.remove_work(item["refKey"])
        return

    try:
        attempt = records.find_attempt(tour_id, order_id, refund["attemptId"])
        provider = attempt["provider"]
        result = adapter_for(provider).query_refund(refund["providerRefundRef"])
        if result.status != GatewayRefundStatus.PENDING:
            if refunds.apply_refund_event(provider, result) != Outcome.REFUSED:
                lookup.remove_work(item["refKey"])
                return
    except Exception as error:  # pylint: disable=broad-exception-caught
        _log_failure("Refund status check failed", item, error)

    deadline = _deadline(refund["updatedAt"], config)
    if _now() < deadline:
        _check_again(item, config, deadline)
        return
    # The refund stays PENDING: failing it would allow the money to be sent twice.
    exceptions.raise_exception(
        exceptions.UNKNOWN_ATTEMPT,
        tour_id,
        order_id,
        f"{refund['refundId']}#{int(refund.get('sends') or 0)}",
        {"refundId": refund["refundId"], "attemptId": refund["attemptId"]},
    )
    lookup.remove_work(item["refKey"])


# ----------------------------------------------------------------------------
# Request expiry
# ----------------------------------------------------------------------------


def _expire(order: Record) -> None:
    tour_id, order_id = order["tourId"], order["orderId"]
    store.try_commit(
        [
            records.order_move_op(
                tour_id, order_id, OrderStatus.OPEN, OrderStatus.EXPIRED
            ),
            timeline.event_op(
                tour_id,
                order_id,
                timeline.ORDER_EXPIRED,
                timeline.SYSTEM,
                OrderStatus.OPEN.value,
                OrderStatus.EXPIRED.value,
            ),
            lookup.unwatch_expiry_op(order_id),
        ]
    )


def _settle_for_expiry(order: Record, config: Record, work: Work) -> None:
    """Ask about the attempt in progress of a request that has run out."""
    found = records.load_records(order["tourId"], order["orderId"])
    latest = found["attempts"][-1]
    if latest["attemptStatus"] == AttemptStatus.INITIATED.value:
        # No session was created: released once the creating request is surely over.
        attempts.settle_active(found["order"], latest)
        return
    watch = work.get(f"WATCH#ATTEMPT#{latest['attemptId']}")
    if watch:
        _check_attempt(watch, config)


def _check_expiry(item: Record, config: Record, work: Work) -> None:
    tour_id, order_id = item["tourId"], item["orderId"]
    order = records.find_order(tour_id, order_id)
    if not order or order["status"] not in _PAYABLE:
        lookup.remove_work(item["refKey"])
        return
    if order["expiresAt"] > utc_now_iso():
        lookup.reschedule(item["refKey"], order["expiresAt"], 0)
        return

    if order["status"] == OrderStatus.IN_PROGRESS.value:
        _settle_for_expiry(order, config, work)
        order = records.find_order(tour_id, order_id)
    if order["status"] == OrderStatus.OPEN.value:
        _expire(order)
    elif order["status"] == OrderStatus.IN_PROGRESS.value:
        # The provider could not be asked; try again with the next run.
        lookup.reschedule(item["refKey"], utc_now_iso(), 0)


# ----------------------------------------------------------------------------
# Run
# ----------------------------------------------------------------------------


def _check(item: Record, config: Record, work: Work) -> None:
    ref_key = item["refKey"]
    if ref_key.startswith("WATCH#ATTEMPT#"):
        _check_attempt(item, config)
    elif ref_key.startswith("WATCH#REFUND#"):
        _check_refund(item, config)
    else:
        _check_expiry(item, config, work)


def _emit_backlog() -> None:
    """Payments without a final answer for too long, and those given up."""
    since = _iso(_now() - timedelta(minutes=BACKLOG_MINUTES))
    waiting = sum(
        item["refKey"].startswith("WATCH#ATTEMPT#")
        and item.get("createdAt", since) < since
        for item in lookup.work_items(lookup.WATCH_SHARD)
    )
    metrics.count(metrics.PENDING_OLDER_THAN_30M, waiting)
    metrics.count(
        metrics.UNKNOWN_ATTEMPTS,
        exceptions.open_count_of(exceptions.UNKNOWN_ATTEMPT),
    )


def _process(config: Record) -> int:
    items: List[Record] = lookup.work_items(lookup.WATCH_SHARD)
    work = {item["refKey"]: item for item in items}
    now = utc_now_iso()
    due = [item for item in items if item["nextCheckAt"] <= now][:MAX_ITEMS]
    for item in due:
        try:
            _check(item, config, work)
        except Exception as error:  # pylint: disable=broad-exception-caught
            # One bad item must not stop the others, nor stay first in line.
            _log_failure("Payment work item failed", item, error)
            lookup.reschedule(
                item["refKey"],
                _iso(_now() + timedelta(minutes=config["pollIntervalMinutes"])),
                int(item.get("checks") or 0),
            )
    return len(due)


def run() -> Optional[int]:
    """One cycle: the number of items checked, ``None`` when it was not yet time."""
    config = settings.get_settings()
    if not jobs.start_if_due(JOB, config["pollIntervalMinutes"], LEASE_SECONDS):
        return None
    try:
        checked = _process(config)
        _emit_backlog()
    finally:
        jobs.release(JOB)
    return checked
