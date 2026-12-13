"""``PaymentLookup`` items written for an attempt: provider reference and poller work."""

from datetime import datetime, timedelta, timezone

from foundation.store import Operation, lookup_table

# ``PendingIndex`` shard of the status poller's work items. The mock gateway uses its
# own ``MOCKDAY#`` shards in the same index.
WATCH_SHARD = "WATCH"
# Payment records are kept for 8 years.
RETENTION = timedelta(days=2922)


def _put(item: dict) -> Operation:
    return {"Put": {"TableName": lookup_table(), "Item": item}}


def provider_order_op(
    provider: str, provider_order_ref: str, tour_id: str, order_id: str, attempt_id: str
) -> Operation:
    """``PORDER#``: finds the attempt a provider's callback is about."""
    return _put(
        {
            "refKey": f"PORDER#{provider}#{provider_order_ref}",
            "tourId": tour_id,
            "orderId": order_id,
            "attemptId": attempt_id,
            "expiresAt": int((datetime.now(timezone.utc) + RETENTION).timestamp()),
        }
    )


def _watch_key(attempt_id: str) -> str:
    return f"WATCH#ATTEMPT#{attempt_id}"


def watch_attempt_op(
    tour_id: str, order_id: str, attempt_id: str, delay_minutes: int
) -> Operation:
    """``WATCH#``: the status poller checks the attempt if no callback arrives."""
    due = datetime.now(timezone.utc) + timedelta(minutes=delay_minutes)
    return _put(
        {
            "refKey": _watch_key(attempt_id),
            "pendingShard": WATCH_SHARD,
            "nextCheckAt": due.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tourId": tour_id,
            "orderId": order_id,
            "attemptId": attempt_id,
            "checks": 0,
        }
    )


def unwatch_attempt_op(attempt_id: str) -> Operation:
    """Remove the poller's work item of a finished attempt."""
    return {
        "Delete": {
            "TableName": lookup_table(),
            "Key": {"refKey": _watch_key(attempt_id)},
        }
    }
