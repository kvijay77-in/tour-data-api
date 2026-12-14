"""``PaymentLookup`` items: provider references, scheduled work and the replay guard."""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from botocore.exceptions import ClientError

from dynamodb_utils import get_table
from models import utc_now_iso

from foundation.store import Operation, lookup_table

# ``PendingIndex`` shard of the status poller's work items. The mock gateway uses its
# own ``MOCKDAY#`` shards in the same index.
WATCH_SHARD = "WATCH"
# Shard of the online successes that no settlement has listed yet.
SETTLEMENT_SHARD = "SETTLE"
# Payment records are kept for 8 years.
RETENTION = timedelta(days=2922)
# A provider repeats a callback for days at most.
CALLBACK_RETENTION = timedelta(days=30)


def _put(item: dict) -> Operation:
    return {"Put": {"TableName": lookup_table(), "Item": item}}


def _expires_at(retention: timedelta) -> int:
    return int((datetime.now(timezone.utc) + retention).timestamp())


def _get(ref_key: str) -> Optional[Dict[str, Any]]:
    table = get_table("PAYMENT_LOOKUP_TABLE")
    return table.get_item(Key={"refKey": ref_key}, ConsistentRead=True).get("Item")


def _reference_op(
    ref_key: str, tour_id: str, order_id: str, attempt_id: str
) -> Operation:
    return _put(
        {
            "refKey": ref_key,
            "tourId": tour_id,
            "orderId": order_id,
            "attemptId": attempt_id,
            "expiresAt": _expires_at(RETENTION),
        }
    )


def provider_order_op(
    provider: str, provider_order_ref: str, tour_id: str, order_id: str, attempt_id: str
) -> Operation:
    """``PORDER#``: finds the attempt a provider's callback is about."""
    ref_key = f"PORDER#{provider}#{provider_order_ref}"
    return _reference_op(ref_key, tour_id, order_id, attempt_id)


def provider_order(provider: str, provider_order_ref: str) -> Optional[Dict[str, Any]]:
    """``{tourId, orderId, attemptId}`` of a provider's order reference."""
    return _get(f"PORDER#{provider}#{provider_order_ref}")


def provider_txn_op(
    provider: str, provider_txn_ref: str, tour_id: str, order_id: str, attempt_id: str
) -> Operation:
    """``PTXN#``: finds the attempt a settlement line is about."""
    ref_key = f"PTXN#{provider}#{provider_txn_ref}"
    return _reference_op(ref_key, tour_id, order_id, attempt_id)


def provider_refund_op(
    provider: str,
    provider_refund_ref: str,
    tour_id: str,
    order_id: str,
    attempt_id: str,
    refund_id: str,
) -> Operation:
    """``PREFUND#``: finds the refund a callback or settlement line is about."""
    ref_key = f"PREFUND#{provider}#{provider_refund_ref}"
    operation = _reference_op(ref_key, tour_id, order_id, attempt_id)
    operation["Put"]["Item"]["refundId"] = refund_id
    return operation


def provider_refund(
    provider: str, provider_refund_ref: str
) -> Optional[Dict[str, Any]]:
    """``{tourId, orderId, attemptId, refundId}`` of a provider's refund reference."""
    return _get(f"PREFUND#{provider}#{provider_refund_ref}")


def utr_op(utr: str, tour_id: str, order_id: str, attempt_id: str) -> Operation:
    """``UTR#``: finds the attempt of a bank reference."""
    return _reference_op(f"UTR#{utr}", tour_id, order_id, attempt_id)


def _callback_key(provider: str, event_id: str) -> str:
    return f"CBEVT#{provider}#{event_id}"


def callback_seen(provider: str, event_id: str) -> bool:
    """Whether this change was already applied."""
    return _get(_callback_key(provider, event_id)) is not None


def record_callback(provider: str, event_id: str) -> None:
    """Remember an applied change. Call it only after its writes are durable."""
    try:
        get_table("PAYMENT_LOOKUP_TABLE").put_item(
            Item={
                "refKey": _callback_key(provider, event_id),
                "expiresAt": _expires_at(CALLBACK_RETENTION),
            },
            ConditionExpression="attribute_not_exists(refKey)",
        )
    except ClientError as error:
        # A concurrent delivery of the same callback got there first.
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def provider_txn(provider: str, provider_txn_ref: str) -> Optional[Dict[str, Any]]:
    """``{tourId, orderId, attemptId}`` of a provider's transaction reference."""
    return _get(f"PTXN#{provider}#{provider_txn_ref}")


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
            "createdAt": utc_now_iso(),
            "checks": 0,
        }
    )


def _refund_watch_key(refund_id: str) -> str:
    return f"WATCH#REFUND#{refund_id}"


def watch_refund_op(
    tour_id: str, order_id: str, refund_id: str, delay_minutes: int
) -> Operation:
    """``WATCH#``: the status poller checks a gateway refund until it is final."""
    due = datetime.now(timezone.utc) + timedelta(minutes=delay_minutes)
    return _put(
        {
            "refKey": _refund_watch_key(refund_id),
            "pendingShard": WATCH_SHARD,
            "nextCheckAt": due.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tourId": tour_id,
            "orderId": order_id,
            "refundId": refund_id,
            "checks": 0,
        }
    )


def _delete(ref_key: str) -> Operation:
    return {"Delete": {"TableName": lookup_table(), "Key": {"refKey": ref_key}}}


def unwatch_attempt_op(attempt_id: str) -> Operation:
    """Remove the poller's work item of a finished attempt."""
    return _delete(_watch_key(attempt_id))


def unwatch_refund_op(refund_id: str) -> Operation:
    """Remove the poller's work item of a finished refund."""
    return _delete(_refund_watch_key(refund_id))


def _expiry_key(order_id: str) -> str:
    return f"WATCH#EXPIRY#{order_id}"


def watch_expiry_op(tour_id: str, order_id: str, expires_at: str) -> Operation:
    """``WATCH#``: the status poller expires the request at ``expires_at``."""
    return _put(
        {
            "refKey": _expiry_key(order_id),
            "pendingShard": WATCH_SHARD,
            "nextCheckAt": expires_at,
            "tourId": tour_id,
            "orderId": order_id,
        }
    )


def unwatch_expiry_op(order_id: str) -> Operation:
    """Remove the expiry work item of a paid or cancelled request."""
    return _delete(_expiry_key(order_id))


def work_items(shard: str, until: Optional[str] = None) -> List[Dict[str, Any]]:
    """Work items of a shard, the earliest first; ``until`` limits their time."""
    query: Dict[str, Any] = {
        "IndexName": "PendingIndex",
        "KeyConditionExpression": "pendingShard = :shard",
        "ExpressionAttributeValues": {":shard": shard},
    }
    if until:
        query["KeyConditionExpression"] += " AND nextCheckAt <= :until"
        query["ExpressionAttributeValues"][":until"] = until
    items: List[Dict[str, Any]] = []
    while True:
        page = get_table("PAYMENT_LOOKUP_TABLE").query(**query)
        items.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            return items
        query["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def reschedule(ref_key: str, next_check_at: str, checks: int) -> None:
    """Move a work item to its next check. A finished one is not brought back."""
    try:
        get_table("PAYMENT_LOOKUP_TABLE").update_item(
            Key={"refKey": ref_key},
            UpdateExpression="SET nextCheckAt = :next, checks = :checks",
            ConditionExpression="attribute_exists(refKey)",
            ExpressionAttributeValues={":next": next_check_at, ":checks": checks},
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def remove_work(ref_key: str) -> None:
    """Delete a work item."""
    get_table("PAYMENT_LOOKUP_TABLE").delete_item(Key={"refKey": ref_key})


def _settlement_wait_key(attempt_id: str) -> str:
    return f"SETTLEWAIT#{attempt_id}"


def await_settlement_op(
    tour_id: str, order_id: str, attempt_id: str, paid_at: str
) -> Operation:
    """``SETTLEWAIT#``: an online success that a settlement should list."""
    return _put(
        {
            "refKey": _settlement_wait_key(attempt_id),
            "pendingShard": SETTLEMENT_SHARD,
            "nextCheckAt": paid_at,
            "tourId": tour_id,
            "orderId": order_id,
            "attemptId": attempt_id,
            "expiresAt": _expires_at(RETENTION),
        }
    )


def settlement_listed(attempt_id: str) -> None:
    """A settlement listed the success: nothing is missing."""
    remove_work(_settlement_wait_key(attempt_id))


def settlement_id(provider: str, provider_ref: str, proposed_id: str) -> str:
    """``SETTLEREF#``: the platform's ID of a provider's settlement, kept on the
    first ``proposed_id``, so a settlement fetched again is stored under the same one.
    """
    ref_key = f"SETTLEREF#{provider}#{provider_ref}"
    try:
        get_table("PAYMENT_LOOKUP_TABLE").put_item(
            Item={
                "refKey": ref_key,
                "settlementId": proposed_id,
                "expiresAt": _expires_at(RETENTION),
            },
            ConditionExpression="attribute_not_exists(refKey)",
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return _get(ref_key)["settlementId"]
    return proposed_id
