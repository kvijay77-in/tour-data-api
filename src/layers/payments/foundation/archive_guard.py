"""The check before a tour is archived: no order or refund may still be moving."""

from typing import Dict

from botocore.exceptions import ClientError

from dynamodb_utils import get_tour_table

from foundation import records
from foundation.models import OrderStatus, RefundStatus


def unsettled(tour_id: str) -> Dict[str, int]:
    """``{ordersInProgress, refundsPending}`` of the tour; zeros without a ``Payment``
    table.

    The table itself is read, consistently: its indexes lag behind, and a refund the
    status poller has given up on has no work item any more.
    """
    scan = {
        "FilterExpression": (
            "(sk = :order AND #status = :inProgress)"
            " OR refundStatus IN (:requested, :pending)"
        ),
        "ProjectionExpression": "sk",
        "ExpressionAttributeNames": {"#status": "status"},
        "ExpressionAttributeValues": {
            ":order": "ORDER",
            ":inProgress": OrderStatus.IN_PROGRESS.value,
            ":requested": RefundStatus.REQUESTED.value,
            ":pending": RefundStatus.PENDING.value,
        },
        "ConsistentRead": True,
    }
    counts = {"ordersInProgress": 0, "refundsPending": 0}
    try:
        while True:
            page = get_tour_table("Payment", tour_id).scan(**scan)
            for item in page["Items"]:
                name = "ordersInProgress" if item["sk"] == "ORDER" else "refundsPending"
                counts[name] += 1
            if "LastEvaluatedKey" not in page:
                break
            scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    except ClientError as error:
        if not records.missing_table(error):
            raise
    return counts
