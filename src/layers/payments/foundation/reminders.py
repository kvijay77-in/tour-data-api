"""Payment due reminders sent by staff (``PAYMENT_DUE_REMINDER``).

A reminder goes to participants with an ``OPEN`` payment request or an unpaid activity
they could pay today. Somebody with a payment in progress is not reminded.
"""

from typing import Any, Dict, List, Set, Tuple

from botocore.exceptions import ClientError

import applicant_service
import event_engine
from dynamodb_utils import batch_get_tour_items, query_tour_items
from models import utc_now_iso
from validation import ValidationError, validate_activity_id, validate_event_id

from foundation import audit, notify, orders, records
from foundation.api import validate_order_id
from foundation.errors import PaymentError
from foundation.models import OrderPurpose, OrderStatus

MAX_RECIPIENTS = 1000
_ACTIVITY_FIELDS = {"eventId", "activityId"}

Record = Dict[str, Any]
# ``(occurrenceId, participantId, profileId)``
Due = Tuple[str, str, str]


def validate_reminder(body: Dict[str, Any]) -> Dict[str, Any]:
    """Either ``{ orderIds }`` or ``{ eventId, activityId }``."""
    if set(body) == {"orderIds"}:
        ids = body["orderIds"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_RECIPIENTS:
            raise ValidationError(
                f"orderIds must be a list of 1 to {MAX_RECIPIENTS} IDs"
            )
        for order_id in ids:
            validate_order_id(order_id)
        return {"orderIds": list(dict.fromkeys(ids))}
    if set(body) == _ACTIVITY_FIELDS and all(
        isinstance(value, str) for value in body.values()
    ):
        validate_event_id(body["eventId"])
        validate_activity_id(body["activityId"])
        return dict(body)
    raise ValidationError(
        "The body must be either { orderIds } or { eventId, activityId }"
    )


def _paying(tour_id: str, event_id: str, activity_id: str) -> Set[Tuple[str, str]]:
    """``(occurrenceId, participantId)`` with a payment of the activity in progress."""
    found = query_tour_items(
        "Payment",
        tour_id,
        key_condition_expression="#status = :status",
        expression_values={":status": OrderStatus.IN_PROGRESS.value},
        expression_names={"#status": "status"},
        index_name="StatusIndex",
    )
    return {
        (order["occurrenceId"], order["participantId"])
        for order in found
        if order.get("eventId") == event_id and order.get("activityId") == activity_id
    }


def _due_for_activity(tour_id: str, event_id: str, activity_id: str) -> List[Due]:
    """Who could pay for the activity today and has not."""
    definition, activity = orders.payable_activity(
        tour_id, {"eventId": event_id, "activityId": activity_id}
    )
    paying = _paying(tour_id, event_id, activity_id)
    return [
        due
        for due in event_engine.self_record_candidates(tour_id, definition, activity)
        if due[:2] not in paying
    ]


def _orders_of(tour_id: str, order_ids: List[str]) -> List[Record]:
    """The orders in the given order; ``404`` when one of them is unknown."""
    keys = [{"orderId": order_id, "sk": "ORDER"} for order_id in order_ids]
    found = {
        item["orderId"]: item for item in batch_get_tour_items("Payment", tour_id, keys)
    }
    unknown = [order_id for order_id in order_ids if order_id not in found]
    if unknown:
        raise PaymentError(
            "PAYMENT_ORDER_NOT_FOUND",
            "Payment order not found",
            404,
            {"orderIds": unknown},
        )
    return [found[order_id] for order_id in order_ids]


def _profiles_of_orders(tour_id: str, order_ids: List[str]) -> List[str]:
    """The payers of the ``OPEN`` orders that can still be paid."""
    now = utc_now_iso()
    # One lookup per activity, however many of its orders are named.
    activities: Dict[Tuple[str, str], Set[Tuple[str, str]]] = {}

    def due(order: Record) -> bool:
        if order["status"] != OrderStatus.OPEN.value:
            return False
        if order["purpose"] == OrderPurpose.REQUEST.value:
            return order["expiresAt"] > now
        key = (order["eventId"], order["activityId"])
        if key not in activities:
            try:
                activities[key] = {
                    entry[:2] for entry in _due_for_activity(tour_id, *key)
                }
            except PaymentError:
                # The event or activity no longer asks for a payment.
                activities[key] = set()
        return (order["occurrenceId"], order["participantId"]) in activities[key]

    return [
        order["profileId"] for order in _orders_of(tour_id, order_ids) if due(order)
    ]


def _profiles_of_activity(tour_id: str, event_id: str, activity_id: str) -> List[str]:
    found = _due_for_activity(tour_id, event_id, activity_id)
    found.sort(key=lambda due: applicant_service.participant_number(due[1]))
    return [profile_id for _, _, profile_id in found]


def send_reminder(tour_id: str, actor: str, request: Record) -> Dict[str, Any]:
    """Remind the payers of a validated request: ``{recipients, truncated}``."""
    orders.require_payments_available(tour_id)
    try:
        if "orderIds" in request:
            profile_ids = _profiles_of_orders(tour_id, request["orderIds"])
        else:
            profile_ids = _profiles_of_activity(
                tour_id, request["eventId"], request["activityId"]
            )
    except ClientError as error:
        if not records.missing_table(error):
            raise
        raise PaymentError(
            "TOUR_NOT_PROVISIONED", f"Tour '{tour_id}' is not provisioned"
        ) from error

    profile_ids = list(dict.fromkeys(profile_ids))
    truncated = len(profile_ids) > MAX_RECIPIENTS
    profile_ids = profile_ids[:MAX_RECIPIENTS]
    if profile_ids:
        notify.payments_due(tour_id, profile_ids, actor)
    audit.log_audit(
        "PAYMENT_REMINDER_SENT", actor, tourId=tour_id, count=len(profile_ids)
    )
    return {"recipients": len(profile_ids), "truncated": truncated}
