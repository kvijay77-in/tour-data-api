"""Reads of the ``Payment-{tourId}`` records."""

from typing import Any, Dict, Optional

from botocore.exceptions import ClientError

from dynamodb_utils import get_tour_table


def _record(tour_id: str, order_id: str, sk: str) -> Optional[Dict[str, Any]]:
    try:
        response = get_tour_table("Payment", tour_id).get_item(
            Key={"orderId": order_id, "sk": sk}, ConsistentRead=True
        )
    except ClientError as error:
        # A tour that was never provisioned (or is archived) has no payments.
        if error.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        return None
    return response.get("Item")


def find_order(tour_id: str, order_id: str) -> Optional[Dict[str, Any]]:
    """The order record, ``None`` when unknown."""
    return _record(tour_id, order_id, "ORDER")


def find_attempt(
    tour_id: str, order_id: str, attempt_id: str
) -> Optional[Dict[str, Any]]:
    """An attempt of the order, ``None`` when unknown."""
    return _record(tour_id, order_id, f"ATTEMPT#{attempt_id}")
