"""Orders of the ``Payment-{tourId}`` table: create, pay and read them.

The request handlers pass the caller's ``profileId``, resolved from the login; an order
of another rider looks the same as an unknown one.
"""

import base64
import binascii
import json
from typing import Any, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

import event_engine
import event_payments
from dynamodb_utils import (
    get_item,
    get_tour_item,
    get_tour_table,
    get_tour_table_name,
    query_items,
    query_tour_items,
)
from event_effects import scope_of
from models import ParticipantScope, TourStatus, utc_now_iso
from validation import (
    ValidationError,
    validate_activity_id,
    validate_event_id,
    validate_occurrence_id,
)

from foundation import attempts, identity, rate_limit, settings, store, timeline, views
from foundation.errors import PaymentError
from foundation.ids import new_id
from foundation.models import OrderPurpose, OrderStatus, PaymentOrder

ACTIVITY_FIELDS = ("eventId", "occurrenceId", "activityId")
_CLOSED = {
    OrderStatus.EXPIRED.value,
    OrderStatus.CANCELLED.value,
    OrderStatus.REVERSED.value,
}
_CREATE_TRIES = 3

Record = Dict[str, Any]
Result = Tuple[int, Dict[str, Any]]


# ----------------------------------------------------------------------------
# Reads
# ----------------------------------------------------------------------------


def _missing_table(error: ClientError) -> bool:
    """A tour that was never provisioned (or is archived) has no payments."""
    return error.response["Error"]["Code"] == "ResourceNotFoundException"


def _record(tour_id: str, order_id: str, sk: str) -> Optional[Record]:
    try:
        response = get_tour_table("Payment", tour_id).get_item(
            Key={"orderId": order_id, "sk": sk}, ConsistentRead=True
        )
    except ClientError as error:
        if not _missing_table(error):
            raise
        return None
    return response.get("Item")


def find_order(tour_id: str, order_id: str) -> Optional[Record]:
    """The order record, ``None`` when unknown."""
    return _record(tour_id, order_id, "ORDER")


def find_attempt(tour_id: str, order_id: str, attempt_id: str) -> Optional[Record]:
    """An attempt of the order, ``None`` when unknown."""
    return _record(tour_id, order_id, f"ATTEMPT#{attempt_id}")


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
        if not _missing_table(error):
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


def _own_records(tour_id: str, order_id: str, profile_id: str) -> Dict[str, Any]:
    records = load_records(tour_id, order_id)
    if not records or records["order"].get("profileId") != profile_id:
        raise PaymentError("PAYMENT_ORDER_NOT_FOUND", "Payment order not found", 404)
    return records


def list_orders_for_participants(
    tour_id: str, profile_id: str, ids: Dict[str, str]
) -> List[Record]:
    """The caller's order records under each of their participant IDs, newest first."""
    found: Dict[str, Record] = {}
    for participant_id in set(ids.values()):
        try:
            items = query_tour_items(
                "Payment",
                tour_id,
                key_condition_expression="participantId = :participantId",
                expression_values={":participantId": participant_id},
                index_name="ParticipantIndex",
            )
        except ClientError as error:
            if not _missing_table(error):
                raise
            return []
        found.update(
            (item["orderId"], item)
            for item in items
            if item.get("profileId") == profile_id
        )
    return sorted(found.values(), key=_age, reverse=True)


def _age(order: Record) -> Tuple[str, str]:
    return order["createdAt"], order["orderId"]


def _views(tour_id: str, orders: List[Record]) -> List[Dict[str, Any]]:
    loaded = (load_records(tour_id, order["orderId"]) for order in orders)
    return [views.rider_order(records) for records in loaded if records]


def get_order(tour_id: str, profile_id: str, order_id: str) -> Dict[str, Any]:
    """One own order as its rider sees it."""
    return views.rider_order(_own_records(tour_id, order_id, profile_id))


def list_tour_orders(
    event: Dict[str, Any], tour_id: str, profile_id: str
) -> List[Dict[str, Any]]:
    """The caller's activity and request orders of one tour, newest first."""
    ids = identity.participant_ids(event, tour_id, profile_id)
    return _views(tour_id, list_orders_for_participants(tour_id, profile_id, ids))


def _decode_token(token: str) -> Tuple[str, str]:
    try:
        created_at, order_id = json.loads(base64.urlsafe_b64decode(token.encode()))
        return str(created_at), str(order_id)
    except (binascii.Error, ValueError, TypeError) as error:
        raise ValidationError("nextToken is not valid") from error


def list_all_orders(
    event: Dict[str, Any], profile_id: str, limit: int, next_token: Optional[str]
) -> Dict[str, Any]:
    """The caller's orders across the tours in ``RiderTours``, newest first."""
    after = _decode_token(next_token) if next_token else None
    rows = query_items(
        "RIDER_TOURS_TABLE",
        key_condition_expression="profileId = :profileId",
        expression_values={":profileId": profile_id},
    )
    found: List[Record] = []
    for row in rows:
        tour_id = row["tourId"]
        ids = identity.participant_ids(event, tour_id, profile_id)
        found.extend(list_orders_for_participants(tour_id, profile_id, ids))
    found.sort(key=_age, reverse=True)
    if after:
        found = [order for order in found if _age(order) < after]

    page = found[:limit]
    names: Dict[str, str] = {}
    result = []
    for order in page:
        tour_id = order["tourId"]
        if tour_id not in names:
            tour = get_item("TOUR_MASTER_TABLE", {"tourId": tour_id}) or {}
            names[tour_id] = tour.get("name") or tour_id
        for view in _views(tour_id, [order]):
            result.append({**view, "tourName": names[tour_id]})
    token = None
    if len(found) > len(page):
        token = base64.urlsafe_b64encode(json.dumps(_age(page[-1])).encode()).decode()
    return {"orders": result, "nextToken": token}


# ----------------------------------------------------------------------------
# Rules
# ----------------------------------------------------------------------------


def _require_payments_available(tour_id: str) -> None:
    tour = get_item("TOUR_MASTER_TABLE", {"tourId": tour_id})
    if not tour:
        raise PaymentError("TOUR_NOT_FOUND", f"Tour '{tour_id}' not found", 404)
    # An archived tour keeps paymentsEnabled but no longer has tables.
    if tour.get("status") == TourStatus.ARCHIVED.value or not (
        settings.payments_available(tour)
    ):
        raise PaymentError("PAYMENTS_DISABLED", "Online payment is not available")


def _check_rate_limit(profile_id: str) -> None:
    limit = settings.get_settings()["riderRateLimit"]
    rate_limit.check(profile_id, limit["count"], limit["windowMinutes"])


def validate_activity_request(body: Dict[str, Any]) -> None:
    """``{ eventId, occurrenceId, activityId }``; an amount is never accepted."""
    if set(body) != set(ACTIVITY_FIELDS) or not all(
        isinstance(value, str) for value in body.values()
    ):
        raise ValidationError(
            "The body must be { eventId, occurrenceId, activityId } with text values"
        )
    validate_event_id(body["eventId"])
    validate_occurrence_id(body["occurrenceId"])
    validate_activity_id(body["activityId"])
    # Otherwise one occurrence could be paid under two different IDs.
    if not body["occurrenceId"].startswith(f"{body['eventId']}#"):
        raise PaymentError("OCCURRENCE_NOT_FOUND", "Occurrence not found.", 404)


def _payable_activity(tour_id: str, request: Record) -> Tuple[Record, Record]:
    """``(definition, activity)`` of an activity that requires payment."""
    definition = get_tour_item("Event", tour_id, {"eventId": request["eventId"]})
    if not definition:
        raise PaymentError("EVENT_NOT_FOUND", "Event not found.", 404)
    activity = next(
        (
            item
            for item in definition.get("activities") or []
            if item.get("activityId") == request["activityId"]
        ),
        None,
    )
    if not activity:
        raise PaymentError("ACTIVITY_NOT_FOUND", "Activity not found.", 404)
    if not event_payments.requires_payment(activity):
        raise PaymentError("PAYMENT_NOT_REQUIRED", "This activity needs no payment")
    return definition, activity


def _require_payable(order: Record) -> None:
    status = order["status"]
    if status == OrderStatus.PAID.value:
        raise PaymentError("ALREADY_PAID", "This is already paid")
    expires_at = order.get("expiresAt")
    if status in _CLOSED or (
        order["purpose"] == OrderPurpose.REQUEST.value
        and status == OrderStatus.OPEN.value
        and expires_at
        and expires_at <= utc_now_iso()
    ):
        raise PaymentError("ORDER_NOT_PAYABLE", "This order can no longer be paid")


def _check_eligibility(
    tour_id: str, request: Record, profile_id: str, ids: Dict[str, str]
) -> event_engine.RecordContext:
    """The Event Engine's self-record checks, with their errors unchanged."""
    context, response = event_engine.check_self_record_eligibility(
        tour_id,
        request["eventId"],
        request["occurrenceId"],
        request["activityId"],
        {
            "profileId": profile_id,
            "riderId": ids.get(ParticipantScope.TOUR_RIDER.value),
        },
    )
    if response:
        error = json.loads(response["body"])["error"]
        raise PaymentError(
            error["code"],
            error["message"],
            response["statusCode"],
            error.get("details"),
        )
    return context


# ----------------------------------------------------------------------------
# Create and pay
# ----------------------------------------------------------------------------


def _guard_key(occurrence_id: str, activity_id: str, participant_id: str) -> Record:
    return {
        "orderId": f"GUARD#{occurrence_id}#{activity_id}#{participant_id}",
        "sk": "GUARD",
    }


def _guarded_order(
    tour_id: str, request: Record, participant_id: str
) -> Optional[Record]:
    key = _guard_key(request["occurrenceId"], request["activityId"], participant_id)
    guard = _record(tour_id, key["orderId"], key["sk"])
    return find_order(tour_id, guard["ownerOrderId"]) if guard else None


def _lock_op(tour_id: str, definition: Record, activity_id: str) -> List[Dict]:
    """Lock the activity's payment block with its first order.

    Conditional on the definition being the one the amount was read from. Nothing to do
    once locked: the block cannot change any more.
    """
    if activity_id in (definition.get("paymentLockedActivityIds") or []):
        return []
    read = definition.get("updatedAt")
    unchanged = "updatedAt = :read" if read else "attribute_not_exists(updatedAt)"
    return [
        {
            "Update": {
                "TableName": get_tour_table_name("Event", tour_id),
                "Key": {"eventId": definition["eventId"]},
                "UpdateExpression": (
                    "SET paymentLockedAt = if_not_exists(paymentLockedAt, :now), "
                    "paymentLockedActivityIds = list_append("
                    "if_not_exists(paymentLockedActivityIds, :empty), :added)"
                ),
                "ConditionExpression": (
                    f"{unchanged} AND "
                    "(attribute_not_exists(paymentLockedActivityIds) "
                    "OR NOT contains(paymentLockedActivityIds, :activityId))"
                ),
                "ExpressionAttributeValues": {
                    ":now": utc_now_iso(),
                    ":empty": [],
                    ":added": [activity_id],
                    ":activityId": activity_id,
                    **({":read": read} if read else {}),
                },
            }
        }
    ]


def _new_order(
    tour_id: str,
    profile_id: str,
    request: Record,
    context: event_engine.RecordContext,
) -> Optional[Record]:
    """Write guard, order, timeline and lock together; ``None`` when something changed."""
    definition = context.event_definition
    activity = context.activity
    order = PaymentOrder(
        orderId=new_id("ord"),
        tourId=tour_id,
        purpose=OrderPurpose.ACTIVITY,
        participantType=context.participant_type,
        participantId=context.participant_id,
        profileId=profile_id,
        title=activity["payment"].get("description") or activity.get("name"),
        amountPaise=int(activity["payment"]["amountPaise"]),
        eventId=request["eventId"],
        occurrenceId=request["occurrenceId"],
        activityId=request["activityId"],
        createdBy=profile_id,
    ).to_item()
    table = store.payment_table(tour_id)
    guard = {
        **_guard_key(
            request["occurrenceId"], request["activityId"], context.participant_id
        ),
        "ownerOrderId": order["orderId"],
    }
    written = store.try_commit(
        [
            {
                "Put": {
                    "TableName": table,
                    "Item": guard,
                    "ConditionExpression": "attribute_not_exists(orderId)",
                }
            },
            {"Put": {"TableName": table, "Item": order}},
            timeline.event_op(
                tour_id,
                order["orderId"],
                timeline.ORDER_CREATED,
                profile_id,
                to_status=OrderStatus.OPEN.value,
            ),
            *_lock_op(tour_id, definition, request["activityId"]),
        ]
    )
    return order if written else None


def _pay(
    order: Record, profile_id: str, gateway: Optional[attempts.Gateway] = None
) -> Result:
    """Hand out the pending attempt of a payable order, or start a new one."""
    tour_id, order_id = order["tourId"], order["orderId"]
    status_code = 201
    attempt = None
    if order["status"] == OrderStatus.IN_PROGRESS.value:
        records = load_records(tour_id, order_id)
        active = records["attempts"][-1]
        if attempts.settle_active(records["order"], active):
            status_code, attempt = 200, active
        else:
            order = find_order(tour_id, order_id)
            _require_payable(order)
    if not attempt:
        attempt = attempts.start(order, profile_id, gateway)
    return status_code, {
        "order": views.rider_order(load_records(tour_id, order_id)),
        "session": views.session(attempt),
    }


def create_activity_order(
    event: Dict[str, Any], tour_id: str, profile_id: str, request: Record
) -> Result:
    """Pay for an activity: find or create its order, then an attempt.

    ``201`` with a new attempt, ``200`` when a pending one already exists.
    """
    _require_payments_available(tour_id)
    _check_rate_limit(profile_id)
    definition, _ = _payable_activity(tour_id, request)
    ids = identity.participant_ids(event, tour_id, profile_id)
    participant_id = ids.get(scope_of(definition))

    order = _guarded_order(tour_id, request, participant_id) if participant_id else None
    # Before eligibility, which would report a paid activity as a duplicate record.
    if order:
        _require_payable(order)
    context = _check_eligibility(tour_id, request, profile_id, ids)
    if order:
        return _pay(order, profile_id)

    gateway = attempts.current_gateway()  # fail before anything is written
    for _ in range(_CREATE_TRIES):
        order = _new_order(tour_id, profile_id, request, context)
        if order:
            return _pay(order, profile_id, gateway)
        order = _guarded_order(tour_id, request, context.participant_id)
        if order:
            _require_payable(order)
            return _pay(order, profile_id, gateway)
        # The event changed while the order was written: check and read it again.
        _payable_activity(tour_id, request)
        context = _check_eligibility(tour_id, request, profile_id, ids)
    raise store.state_changed()


def create_attempt(
    event: Dict[str, Any], tour_id: str, profile_id: str, order_id: str
) -> Result:
    """Pay a request, or retry an order."""
    _require_payments_available(tour_id)
    _check_rate_limit(profile_id)
    order = _own_records(tour_id, order_id, profile_id)["order"]
    _require_payable(order)
    if order["purpose"] == OrderPurpose.ACTIVITY.value:
        request = {field: order[field] for field in ACTIVITY_FIELDS}
        _payable_activity(tour_id, request)
        ids = identity.participant_ids(event, tour_id, profile_id)
        context = _check_eligibility(tour_id, request, profile_id, ids)
        if context.participant_id != order["participantId"]:
            raise PaymentError("ORDER_NOT_PAYABLE", "This order can no longer be paid")
    return _pay(order, profile_id)
