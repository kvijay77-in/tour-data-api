"""Cash and bank-transfer payments recorded by staff.

An offline payment completes its order like an online one. The payments switch and the
activity window do not apply; every other record rule does.
"""

import re
from datetime import date, datetime, timezone
from typing import Any, Dict, Optional, Tuple

import event_engine
from validation import (
    ValidationError,
    validate_activity_id,
    validate_event_id,
    validate_iso_date,
    validate_occurrence_id,
    validate_rider_id,
)

from foundation import attempts, event_bridge, orders, records, store, views
from foundation.api import validate_order_id
from foundation.errors import PaymentError
from foundation.ids import new_id
from foundation.models import (
    AttemptChannel,
    AttemptStatus,
    OfflineMethod,
    OrderPurpose,
    OrderStatus,
    PaymentAttempt,
)

ACTIVITY_FIELDS = (
    "eventId",
    "occurrenceId",
    "activityId",
    "participantType",
    "participantId",
)
PAYMENT_FIELDS = ("method", "reference", "paidOn")
MAX_REFERENCE_LENGTH = 100
_UTR = re.compile(r"\d{12}")

Record = Dict[str, Any]


def validate_request(body: Dict[str, Any]) -> Dict[str, str]:
    """``{orderId}`` or the activity and participant, with how it was paid."""
    fields = ("orderId",) if "orderId" in body else ACTIVITY_FIELDS
    if set(body) != {*fields, *PAYMENT_FIELDS} or not all(
        isinstance(value, str) for value in body.values()
    ):
        raise ValidationError(
            "The body must have either orderId, or "
            f"{', '.join(ACTIVITY_FIELDS)}; and {', '.join(PAYMENT_FIELDS)}, "
            "all as text"
        )
    if "orderId" in body:
        validate_order_id(body["orderId"])
    else:
        validate_event_id(body["eventId"])
        validate_occurrence_id(body["occurrenceId"])
        validate_activity_id(body["activityId"])
        validate_rider_id(body["participantId"], "participantId")
        if not body["occurrenceId"].startswith(f"{body['eventId']}#"):
            raise PaymentError("OCCURRENCE_NOT_FOUND", "Occurrence not found.", 404)

    if body["method"] not in {method.value for method in OfflineMethod}:
        raise ValidationError("method must be CASH or BANK_TRANSFER")
    reference = body["reference"].strip()
    if not 1 <= len(reference) <= MAX_REFERENCE_LENGTH:
        raise ValidationError(f"reference must be 1-{MAX_REFERENCE_LENGTH} characters")
    _validate_paid_on(body["paidOn"])
    return {**body, "reference": reference}


def _validate_paid_on(value: str) -> None:
    validate_iso_date(value, "paidOn")
    try:
        day = date.fromisoformat(value)
    except ValueError as error:
        raise ValidationError("paidOn is not a valid date") from error
    if day > datetime.now(timezone.utc).date():
        raise ValidationError("paidOn cannot be in the future")


def _check_eligibility(
    tour_id: str, request: Record, participant_type: str, participant_id: str
) -> event_engine.RecordContext:
    context, response = event_engine.check_staff_payment_eligibility(
        tour_id,
        request["eventId"],
        request["occurrenceId"],
        request["activityId"],
        participant_type,
        participant_id,
    )
    orders.raise_record_error(response)
    return context


def _find_order(tour_id: str, order_id: str) -> Record:
    order = records.find_order(tour_id, order_id)
    if not order:
        raise PaymentError("PAYMENT_ORDER_NOT_FOUND", "Payment order not found", 404)
    return order


def _activity_order(tour_id: str, request: Record, actor: str) -> Record:
    """The participant's order for the activity, created when there is none."""
    orders.payable_activity(tour_id, request)
    participant_id = request["participantId"]

    def check() -> event_engine.RecordContext:
        return _check_eligibility(
            tour_id, request, request["participantType"], participant_id
        )

    order = orders.guarded_order(tour_id, request, participant_id)
    # Before eligibility, which would report a paid activity as a duplicate record.
    if order:
        orders.require_payable(order)
    context = check()
    if order:
        return order
    participant = context.applicant or context.rider
    return orders.ensure_activity_order(
        tour_id,
        participant["profileId"],
        request,
        context,
        actor,
        check,
        method="MANUAL",
    )


def _existing_order(tour_id: str, order_id: str) -> Record:
    order = _find_order(tour_id, order_id)
    orders.require_payable(order)
    if order["purpose"] == OrderPurpose.ACTIVITY.value:
        request = {field: order[field] for field in orders.ACTIVITY_FIELDS}
        _check_eligibility(
            tour_id, request, order["participantType"], order["participantId"]
        )
    return order


def _without_online_attempt(order: Record) -> Record:
    """The order, ``OPEN``: the money is never taken both online and offline."""
    if order["status"] != OrderStatus.IN_PROGRESS.value:
        return order
    found = records.load_records(order["tourId"], order["orderId"])
    # Asks the provider first: a success is completed, a dead session is released.
    if attempts.settle_active(found["order"], found["attempts"][-1]):
        raise PaymentError(
            "PAYMENT_IN_PROGRESS", "An online payment of this order is in progress"
        )
    order = _find_order(order["tourId"], order["orderId"])
    orders.require_payable(order)
    return order


def _attempt(order: Record, request: Record, actor: str) -> Record:
    method = OfflineMethod(request["method"])
    reference = request["reference"]
    utr: Optional[str] = None
    if method == OfflineMethod.BANK_TRANSFER and _UTR.fullmatch(reference):
        utr = reference
    return PaymentAttempt(
        attemptId=new_id("att"),
        orderId=order["orderId"],
        channel=AttemptChannel.OFFLINE,
        amountPaise=int(order["amountPaise"]),
        status=AttemptStatus.SUCCESS,
        offlineMethod=method,
        offlineReference=reference,
        paidOn=request["paidOn"],
        utr=utr,
        createdBy=actor,
    ).to_item()


def record_payment(
    tour_id: str, actor: str, request: Dict[str, str]
) -> Tuple[int, Dict[str, Any]]:
    """Record a validated offline payment: ``201 {order}``."""
    records.require_tour_tables(records.require_tour(tour_id))
    if "orderId" in request:
        order = _existing_order(tour_id, request["orderId"])
    else:
        order = _activity_order(tour_id, request, actor)
    order = _without_online_attempt(order)

    attempt = _attempt(order, request, actor)
    if not event_bridge.apply_offline_payment(order, attempt, actor):
        raise store.state_changed()
    found = records.load_records(tour_id, order["orderId"])
    return 201, {"order": views.staff_order(found)}
