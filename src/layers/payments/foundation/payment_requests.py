"""Standalone payment requests: an organizer asks participants to pay an amount.

One ``REQUEST`` order per participant. It has no effect on events.
"""

import hashlib
import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

from dynamodb_utils import batch_get_tour_items
from models import ParticipantScope, TourStatus, utc_now_iso
from validation import ValidationError, validate_iso_datetime, validate_rider_id

from foundation import (
    audit,
    lookup,
    notify,
    records,
    settings,
    store,
    timeline,
    views,
)
from foundation.errors import PaymentError
from foundation.ids import new_id
from foundation.models import OrderPurpose, OrderStatus, PaymentOrder

MAX_PARTICIPANTS = 200
MAX_TITLE_LENGTH = 100
MAX_NOTES_LENGTH = 500
MAX_REASON_LENGTH = 500
MIN_AMOUNT_PAISE = 100
_REQUIRED = {"participants", "title", "amountPaise", "expiresAt"}
_TOUR_STATUSES = {
    TourStatus.OPEN.value,
    TourStatus.ACTIVE.value,
    TourStatus.COMPLETED.value,
}
# Participant type -> its tour table and key.
_PARTICIPANTS = {
    ParticipantScope.TOUR_RIDER.value: ("TourRider", "riderId"),
    ParticipantScope.APPLICANT.value: ("TourApplicant", "preRegistrationId"),
}

Record = Dict[str, Any]
Participant = Tuple[str, str]


def _text(value: Any, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise ValidationError(f"{field} must be 1-{maximum} characters")
    return value.strip()


def _participants(value: Any) -> List[Participant]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PARTICIPANTS:
        raise ValidationError(
            f"participants must be a list of 1 to {MAX_PARTICIPANTS} entries"
        )
    found: List[Participant] = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {
            "participantType",
            "participantId",
        }:
            raise ValidationError(
                "Each participant must be { participantType, participantId }"
            )
        if entry["participantType"] not in list(_PARTICIPANTS):
            raise ValidationError("participantType must be TOUR_RIDER or APPLICANT")
        validate_rider_id(entry["participantId"], "participantId")
        found.append((entry["participantType"], entry["participantId"]))
    if len(set(found)) != len(found):
        raise ValidationError("participants must not repeat")
    return found


def _utc_time(value: Any) -> str:
    """``expiresAt`` as whole seconds, so stored times compare as text."""
    if not isinstance(value, str):
        raise ValidationError("expiresAt must be an ISO 8601 UTC time")
    validate_iso_datetime(value, "expiresAt")
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_request(body: Dict[str, Any]) -> Dict[str, Any]:
    """The checks of the body alone; amount limit and expiry are checked on create."""
    if not _REQUIRED <= set(body) <= _REQUIRED | {"notes"}:
        raise ValidationError(
            "The body must be { participants, title, amountPaise, expiresAt, notes? }"
        )
    amount = body["amountPaise"]
    if type(amount) is not int:  # pylint: disable=unidiomatic-typecheck
        raise ValidationError("amountPaise must be an integer number of paise")
    notes = body.get("notes")
    if notes is not None:
        notes = _text(notes, "notes", MAX_NOTES_LENGTH)
    return {
        "participants": _participants(body["participants"]),
        "title": _text(body["title"], "title", MAX_TITLE_LENGTH),
        "amountPaise": amount,
        "expiresAt": _utc_time(body["expiresAt"]),
        "notes": notes,
    }


def _check_rules(tour_id: str, request: Record) -> None:
    tour = records.require_tour(tour_id)
    if not settings.payments_available(tour):
        raise PaymentError("PAYMENTS_DISABLED", "Online payment is not available")
    if tour.get("status") not in _TOUR_STATUSES:
        raise PaymentError(
            "TOUR_NOT_OPEN_FOR_REQUESTS",
            "Payments can be requested on OPEN, ACTIVE or COMPLETED tours",
        )
    maximum = settings.get_settings()["maxAmountPaise"]
    if not MIN_AMOUNT_PAISE <= request["amountPaise"] <= maximum:
        raise ValidationError(
            f"amountPaise must be from {MIN_AMOUNT_PAISE} to {maximum}"
        )
    if request["expiresAt"] <= utc_now_iso():
        raise ValidationError("expiresAt must be in the future")


def _profile_ids(
    tour_id: str, participants: List[Participant]
) -> Dict[Participant, str]:
    """The profile of every participant; ``404`` when one of them is unknown."""
    found: Dict[Participant, str] = {}
    for participant_type, (table_type, key) in _PARTICIPANTS.items():
        keys = [{key: pid} for kind, pid in participants if kind == participant_type]
        try:
            items = batch_get_tour_items(table_type, tour_id, keys)
        except ClientError as error:
            if not records.missing_table(error):
                raise
            items = []
        found.update(
            ((participant_type, item[key]), item["profileId"])
            for item in items
            if item.get("profileId")
        )
    unknown = [
        {"participantType": kind, "participantId": pid}
        for kind, pid in participants
        if (kind, pid) not in found
    ]
    if unknown:
        raise PaymentError(
            "PARTICIPANT_NOT_FOUND",
            "Participant not found",
            404,
            {"participants": unknown},
        )
    return found


def _create_order(
    tour_id: str,
    actor: str,
    request: Record,
    participant: Participant,
    profile_id: str,
    guard_id: str,
) -> Record:
    """Write one order, or return the one a repeat of this request already wrote."""
    order = PaymentOrder(
        orderId=new_id("ord"),
        tourId=tour_id,
        purpose=OrderPurpose.REQUEST,
        participantType=participant[0],
        participantId=participant[1],
        profileId=profile_id,
        title=request["title"],
        notes=request["notes"],
        amountPaise=request["amountPaise"],
        expiresAt=request["expiresAt"],
        createdBy=actor,
    ).to_item()
    table = store.payment_table(tour_id)
    guard = {"orderId": guard_id, "sk": "GUARD", "ownerOrderId": order["orderId"]}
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
                actor,
                to_status=OrderStatus.OPEN.value,
            ),
            lookup.watch_expiry_op(tour_id, order["orderId"], order["expiresAt"]),
        ]
    )
    if written:
        notify.payment_requested(order)
        return order
    existing = records.get_record(tour_id, guard_id, "GUARD")
    if not existing:
        raise store.state_changed()
    return records.find_order(tour_id, existing["ownerOrderId"])


def create_requests(
    tour_id: str, actor: str, idempotency_key: str, request: Record
) -> List[Dict[str, Any]]:
    """Create the orders of a validated request and return them.

    All participants are checked before anything is written. Each order is written
    with a guard of this request, so a repeat after a partial failure completes it
    without a second order for anybody.
    """
    _check_rules(tour_id, request)
    profiles = _profile_ids(tour_id, request["participants"])
    fingerprint = json.dumps(request, sort_keys=True)
    result = []
    for participant in request["participants"]:
        text = json.dumps([actor, idempotency_key, fingerprint, participant])
        guard_id = f"GUARD#REQUEST#{hashlib.sha256(text.encode()).hexdigest()}"
        order = _create_order(
            tour_id, actor, request, participant, profiles[participant], guard_id
        )
        result.append(
            views.staff_order({"order": order, "attempts": [], "refunds": []})
        )
    audit.log_audit(
        "PAYMENT_REQUESTS_CREATED", actor, tourId=tour_id, count=len(result)
    )
    return result


def _not_cancellable() -> PaymentError:
    return PaymentError(
        "REQUEST_NOT_CANCELLABLE", "Only an open payment request can be cancelled"
    )


def validate_cancel(body: Dict[str, Any]) -> Optional[str]:
    """The optional ``reason``."""
    if not set(body) <= {"reason"}:
        raise ValidationError("The body may only have a reason")
    if body.get("reason") is None:
        return None
    return _text(body["reason"], "reason", MAX_REASON_LENGTH)


def cancel_request(
    tour_id: str, order_id: str, actor: str, reason: Optional[str]
) -> Dict[str, Any]:
    """Cancel an ``OPEN`` request."""
    order = records.find_order(tour_id, order_id)
    if not order:
        raise PaymentError("PAYMENT_ORDER_NOT_FOUND", "Payment order not found", 404)
    if (
        order["purpose"] != OrderPurpose.REQUEST.value
        or order["status"] != OrderStatus.OPEN.value
    ):
        raise _not_cancellable()

    move = records.order_move_op(
        tour_id, order_id, OrderStatus.OPEN, OrderStatus.CANCELLED
    )
    update = move["Update"]
    update["UpdateExpression"] += ", cancelledBy = :actor"
    update["ExpressionAttributeValues"][":actor"] = actor
    if reason:
        # Free text stays on the order: the timeline holds identifiers and codes only.
        update["UpdateExpression"] += ", cancelReason = :reason"
        update["ExpressionAttributeValues"][":reason"] = reason
    if not store.try_commit(
        [
            move,
            timeline.event_op(
                tour_id,
                order_id,
                timeline.REQUEST_CANCELLED,
                actor,
                OrderStatus.OPEN.value,
                OrderStatus.CANCELLED.value,
            ),
            lookup.unwatch_expiry_op(order_id),
        ]
    ):
        # A payment was started or recorded in the meantime.
        raise _not_cancellable()
    audit.log_audit(
        "PAYMENT_REQUEST_CANCELLED", actor, tourId=tour_id, orderId=order_id
    )
    notify.payment_request_cancelled(order, reason)
    return views.staff_order(records.load_records(tour_id, order_id))
