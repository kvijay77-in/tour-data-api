"""Reads and status writes of the ``Payment-{tourId}`` records.

Shared by the rider flows (``orders``, ``attempts``) and the completion bridge.
"""

from typing import Any, Dict, List, Optional, Sequence

from botocore.exceptions import ClientError

from dynamodb_utils import get_tour_table
from models import utc_now_iso

from foundation import store
from foundation.models import OrderStatus

Record = Dict[str, Any]


def missing_table(error: ClientError) -> bool:
    """A tour that was never provisioned (or is archived) has no payments."""
    return error.response["Error"]["Code"] == "ResourceNotFoundException"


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


def load_records(tour_id: str, order_id: str) -> Optional[Dict[str, Any]]:
    """``{order, attempts, refunds}`` (oldest first), ``None`` when unknown."""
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
    by_sk = {item["sk"]: item for item in items}
    if "ORDER" not in by_sk:
        return None
    # IDs are time-ordered, so sort-key order is creation order.
    return {
        "order": by_sk["ORDER"],
        "attempts": [by_sk[sk] for sk in sorted(by_sk) if sk.startswith("ATTEMPT#")],
        "refunds": [by_sk[sk] for sk in sorted(by_sk) if sk.startswith("REFUND#")],
    }


def attempt_update_op(
    tour_id: str,
    attempt: Record,
    expected: str,
    changes: Record,
    remove: Sequence[str] = (),
) -> store.Operation:
    """Change an attempt that still has the expected status."""
    changes = {**changes, "updatedAt": utc_now_iso()}
    names = {f"#{name}": name for name in (*changes, *remove)}
    names["#attemptStatus"] = "attemptStatus"
    expression = "SET " + ", ".join(f"#{name} = :{name}" for name in changes)
    if remove:
        expression += " REMOVE " + ", ".join(f"#{name}" for name in remove)
    return {
        "Update": {
            "TableName": store.payment_table(tour_id),
            "Key": {"orderId": attempt["orderId"], "sk": attempt["sk"]},
            "UpdateExpression": expression,
            "ConditionExpression": "#attemptStatus = :expected",
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": {
                **{f":{name}": value for name, value in changes.items()},
                ":expected": expected,
            },
        }
    }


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
