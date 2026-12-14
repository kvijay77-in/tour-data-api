"""Reads and status writes of the ``Payment-{tourId}`` records.

Shared by the rider flows (``orders``, ``attempts``) and the completion bridge.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

from botocore.exceptions import ClientError

from dynamodb_utils import get_item, get_tour_table
from models import TourStatus, utc_now_iso

from foundation import store
from foundation.errors import PaymentError
from foundation.models import OrderStatus

Record = Dict[str, Any]


def missing_table(error: ClientError) -> bool:
    """A tour that was never provisioned (or is archived) has no payments."""
    return error.response["Error"]["Code"] == "ResourceNotFoundException"


def require_tour(tour_id: str) -> Record:
    """The tour's ``TourMaster`` item; ``404`` when unknown."""
    tour = get_item("TOUR_MASTER_TABLE", {"tourId": tour_id})
    if not tour:
        raise PaymentError("TOUR_NOT_FOUND", f"Tour '{tour_id}' not found", 404)
    return tour


def require_tour_tables(tour: Record) -> None:
    """An unprovisioned or archived tour has no tables to record a payment in."""
    if tour.get("status") == TourStatus.ARCHIVED.value or not tour.get("provisionedAt"):
        raise PaymentError(
            "TOUR_NOT_PROVISIONED", f"Tour '{tour['tourId']}' is not provisioned"
        )


def get_record(tour_id: str, order_id: str, sk: str) -> Optional[Record]:
    """One item of an order, ``None`` when unknown."""
    try:
        response = get_tour_table("Payment", tour_id).get_item(
            Key={"orderId": order_id, "sk": sk}, ConsistentRead=True
        )
    except ClientError as error:
        if not missing_table(error):
            raise
        return None
    return response.get("Item")


def find_order(tour_id: str, order_id: str) -> Optional[Record]:
    """The order record, ``None`` when unknown."""
    return get_record(tour_id, order_id, "ORDER")


def find_attempt(tour_id: str, order_id: str, attempt_id: str) -> Optional[Record]:
    """An attempt of the order, ``None`` when unknown."""
    return get_record(tour_id, order_id, f"ATTEMPT#{attempt_id}")


def group_records(items: List[Record]) -> Optional[Dict[str, Any]]:
    """``{order, attempts, refunds, reversals, timeline}`` (oldest first) of one
    order's items, ``None`` without its ``ORDER`` item.
    """
    by_sk = {item["sk"]: item for item in items}
    if "ORDER" not in by_sk:
        return None

    def of(prefix: str) -> List[Record]:
        # IDs and timeline keys are time-ordered: sort-key order is creation order.
        return [by_sk[sk] for sk in sorted(by_sk) if sk.startswith(prefix)]

    return {
        "order": by_sk["ORDER"],
        "attempts": of("ATTEMPT#"),
        "refunds": of("REFUND#"),
        "reversals": of("REVERSAL#"),
        "timeline": of("EVT#"),
    }


def load_records(tour_id: str, order_id: str) -> Optional[Dict[str, Any]]:
    """``group_records`` of an order, ``None`` when unknown."""
    query = {
        "KeyConditionExpression": "orderId = :orderId",
        "ExpressionAttributeValues": {":orderId": order_id},
        "ConsistentRead": True,
    }
    items: List[Record] = []
    try:
        while True:
            page = get_tour_table("Payment", tour_id).query(**query)
            items.extend(page["Items"])
            if "LastEvaluatedKey" not in page:
                break
            query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    except ClientError as error:
        if not missing_table(error):
            raise
    return group_records(items)


def _status_update_op(
    tour_id: str,
    record: Record,
    status_attribute: str,
    expected: str,
    changes: Record,
    remove: Sequence[str],
) -> store.Operation:
    changes = {**changes, "updatedAt": utc_now_iso()}
    names = {f"#{name}": name for name in (*changes, *remove)}
    names[f"#{status_attribute}"] = status_attribute
    expression = "SET " + ", ".join(f"#{name} = :{name}" for name in changes)
    if remove:
        expression += " REMOVE " + ", ".join(f"#{name}" for name in remove)
    return {
        "Update": {
            "TableName": store.payment_table(tour_id),
            "Key": {"orderId": record["orderId"], "sk": record["sk"]},
            "UpdateExpression": expression,
            "ConditionExpression": f"#{status_attribute} = :expected",
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": {
                **{f":{name}": value for name, value in changes.items()},
                ":expected": expected,
            },
        }
    }


def attempt_update_op(
    tour_id: str,
    attempt: Record,
    expected: str,
    changes: Record,
    remove: Sequence[str] = (),
) -> store.Operation:
    """Change an attempt that still has the expected status."""
    return _status_update_op(
        tour_id, attempt, "attemptStatus", expected, changes, remove
    )


def refund_update_op(
    tour_id: str,
    refund: Record,
    expected: str,
    changes: Record,
    remove: Sequence[str] = (),
) -> store.Operation:
    """Change a refund that still has the expected status."""
    return _status_update_op(tour_id, refund, "refundStatus", expected, changes, remove)


def reversal_update_op(
    tour_id: str, reversal: Record, expected: str, changes: Record
) -> store.Operation:
    """Change a reversal or dispute that still has the expected status."""
    return _status_update_op(tour_id, reversal, "reversalStatus", expected, changes, ())


def order_move_op(
    tour_id: str, order_id: str, expected: OrderStatus, target: OrderStatus
) -> store.Operation:
    """Move an order that still has the expected status."""
    return {
        "Update": {
            "TableName": store.payment_table(tour_id),
            "Key": {"orderId": order_id, "sk": "ORDER"},
            "UpdateExpression": "SET #status = :target, updatedAt = :now",
            "ConditionExpression": "#status = :expected",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":target": target.value,
                ":expected": expected.value,
                ":now": utc_now_iso(),
            },
        }
    }


def end_in_progress_op(order: Record) -> Tuple[store.Operation, OrderStatus]:
    """``(write, new status)`` of an ``IN_PROGRESS`` order whose newest attempt has
    ended: ``OPEN``, or ``EXPIRED`` for a request past its expiry.
    """
    expires_at = order.get("expiresAt")
    expired = expires_at and expires_at <= utc_now_iso()
    target = OrderStatus.EXPIRED if expired else OrderStatus.OPEN
    move = order_move_op(
        order["tourId"], order["orderId"], OrderStatus.IN_PROGRESS, target
    )
    # Unchanged since read: no newer attempt was started meanwhile.
    move["Update"]["ConditionExpression"] += " AND updatedAt = :read"
    move["Update"]["ExpressionAttributeValues"][":read"] = order["updatedAt"]
    return move, target
