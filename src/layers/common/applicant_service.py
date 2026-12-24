"""
Tour registration applicants (pre-tour participants).

An applicant is a rider profile that has pre-registered for a tour. Applicants
live in the tour-specific ``TourApplicant-{tourId}`` table keyed by
``preRegistrationId`` (e.g. ``P7``). The shared ``RiderTours`` row
(``profileId`` + ``tourId``) mirrors the status and both IDs for cross-tour
views and status-based notification audiences. When a Rider ID is allocated a
``TourRider`` row is created and the normal tour-rider lifecycle takes over.

The status transition table below is the single authority for applicant
status changes; event activity configuration only chooses which transition an
activity performs.
"""

from __future__ import annotations

import base64
import binascii
import copy
from typing import Any, Dict, Iterable, List, Optional, Tuple

from botocore.exceptions import ClientError

from dynamodb_utils import (
    batch_get_items,
    get_tour_item,
    get_tour_table,
    get_tour_table_name,
    query_tour_items,
    scan_tour_items,
    shared_table_name,
)
from models import (
    ApplicantStatus,
    EventRecordOutcome,
    InputFieldType,
    ParticipantScope,
    utc_now_iso,
)

STATUS_HISTORY_LIMIT = 50

TRANSITIONS: Dict[str, frozenset] = {
    ApplicantStatus.PRE_REGISTERED.value: frozenset(
        {
            ApplicantStatus.CONFIRMED.value,
            ApplicantStatus.WAIT_LISTED.value,
            ApplicantStatus.NOT_ACCEPTED.value,
            ApplicantStatus.WITHDRAWN.value,
        }
    ),
    ApplicantStatus.WAIT_LISTED.value: frozenset(
        {
            ApplicantStatus.CONFIRMED.value,
            ApplicantStatus.NOT_ACCEPTED.value,
            ApplicantStatus.WITHDRAWN.value,
        }
    ),
    ApplicantStatus.NOT_ACCEPTED.value: frozenset(
        {ApplicantStatus.CONFIRMED.value, ApplicantStatus.WITHDRAWN.value}
    ),
    ApplicantStatus.CONFIRMED.value: frozenset(
        {ApplicantStatus.TOUR_FEE_PAID.value, ApplicantStatus.WITHDRAWN.value}
    ),
    ApplicantStatus.TOUR_FEE_PAID.value: frozenset(
        {ApplicantStatus.REGISTERED.value, ApplicantStatus.WITHDRAWN.value}
    ),
    ApplicantStatus.REGISTERED.value: frozenset(),
    ApplicantStatus.WITHDRAWN.value: frozenset(),
}

STATUS_LABELS = {
    ApplicantStatus.PRE_REGISTERED.value: "Pre-registered",
    ApplicantStatus.CONFIRMED.value: "Confirmed",
    ApplicantStatus.WAIT_LISTED.value: "Wait-listed",
    ApplicantStatus.NOT_ACCEPTED.value: "Not accepted",
    ApplicantStatus.TOUR_FEE_PAID.value: "Tour fee paid",
    ApplicantStatus.REGISTERED.value: "Registered",
    ApplicantStatus.WITHDRAWN.value: "Withdrawn",
}

# Statuses that may record an applicant activity when it sets no eligibleStatuses.
DEFAULT_ELIGIBLE_STATUSES = frozenset(
    status.value
    for status in ApplicantStatus
    if status not in {ApplicantStatus.REGISTERED, ApplicantStatus.WITHDRAWN}
)

# First time an applicant reaches a status, this timestamp field is set.
MILESTONE_FIELDS = {
    ApplicantStatus.CONFIRMED.value: "confirmedAt",
    ApplicantStatus.TOUR_FEE_PAID.value: "tourFeePaidAt",
    ApplicantStatus.REGISTERED.value: "registeredAt",
    ApplicantStatus.WITHDRAWN.value: "withdrawnAt",
}

# TourApplicant field -> RiderTours field
RIDER_TOURS_MILESTONES = {
    "appliedAt": "appliedOn",
    "confirmedAt": "confirmedOn",
    "tourFeePaidAt": "tourFeePaidOn",
    "registeredAt": "registeredOn",
    "withdrawnAt": "withdrawnOn",
}

ALL_STATUSES = frozenset(status.value for status in ApplicantStatus)


def is_valid_status(value: Any) -> bool:
    return isinstance(value, str) and value in ALL_STATUSES


def can_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


def status_label(status: Optional[str]) -> str:
    return STATUS_LABELS.get(status or "", status or "")


def eligible_statuses(activity: Dict[str, Any]) -> frozenset:
    configured = activity.get("eligibleStatuses")
    if configured:
        return frozenset(configured)
    return DEFAULT_ELIGIBLE_STATUSES


def participant_number(participant_id: Optional[str]) -> int:
    """Numeric part of an ID like P12 (for stable ordering); 0 when absent."""
    digits = "".join(ch for ch in str(participant_id or "") if ch.isdigit())
    return int(digits) if digits else 0


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def get_applicant(tour_id: str, pre_registration_id: str) -> Optional[Dict[str, Any]]:
    return get_tour_item(
        "TourApplicant", tour_id, {"preRegistrationId": pre_registration_id}
    )


def get_applicant_by_profile(tour_id: str, profile_id: str) -> Optional[Dict[str, Any]]:
    try:
        items = query_tour_items(
            "TourApplicant",
            tour_id,
            key_condition_expression="profileId = :profileId",
            expression_values={":profileId": profile_id},
            index_name="ProfileIdIndex",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            return None
        raise
    return items[0] if items else None


def all_applicants(tour_id: str) -> List[Dict[str, Any]]:
    return scan_tour_items("TourApplicant", tour_id)


def applicants_by_status(tour_id: str, status: str) -> List[Dict[str, Any]]:
    return query_tour_items(
        "TourApplicant",
        tour_id,
        key_condition_expression="#status = :status",
        expression_values={":status": status},
        expression_names={"#status": "status"},
        index_name="StatusIndex",
    )


def profiles_by_id(profile_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    keys = [{"profileId": pid} for pid in sorted({pid for pid in profile_ids if pid})]
    if not keys:
        return {}
    return {
        item.get("profileId"): item
        for item in batch_get_items("RIDER_PROFILE_TABLE", keys)
    }


def encode_token(offset: int) -> str:
    return base64.urlsafe_b64encode(str(offset).encode("ascii")).decode("ascii")


def decode_token(token: Optional[str]) -> int:
    if not token:
        return 0
    try:
        value = int(base64.urlsafe_b64decode(token.encode("ascii")).decode("ascii"))
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise ValueError("Invalid nextToken") from exc
    if value < 0:
        raise ValueError("Invalid nextToken")
    return value


# ---------------------------------------------------------------------------
# Participant references (roommate) and mutual matching
# ---------------------------------------------------------------------------


def participant_ref_fields(
    event_definitions: Iterable[Dict[str, Any]],
) -> List[Tuple[str, str, str]]:
    """(eventId, activityId, fieldKey) for every PARTICIPANT_REF input field."""
    refs = []
    for definition in event_definitions:
        if definition.get("participantScope") != ParticipantScope.APPLICANT.value:
            continue
        for activity in definition.get("activities") or []:
            for input_field in activity.get("inputFields") or []:
                if input_field.get("type") == InputFieldType.PARTICIPANT_REF.value:
                    refs.append(
                        (
                            definition.get("eventId"),
                            activity.get("activityId"),
                            input_field.get("key"),
                        )
                    )
    return refs


def _ref_value(applicant: Dict[str, Any], activity_id: str, field_key: str) -> Any:
    entry = (applicant.get("activityInputs") or {}).get(activity_id) or {}
    return (entry.get("inputs") or {}).get(field_key)


def participant_refs(
    applicants: List[Dict[str, Any]],
    ref_fields: List[Tuple[str, str, str]],
) -> Dict[str, List[Dict[str, Any]]]:
    """Map preRegistrationId -> its participant references with a mutual flag."""
    by_id = {item.get("preRegistrationId"): item for item in applicants}
    result: Dict[str, List[Dict[str, Any]]] = {}
    for applicant in applicants:
        own_id = applicant.get("preRegistrationId")
        refs = []
        for event_id, activity_id, field_key in ref_fields:
            value = _ref_value(applicant, activity_id, field_key)
            if not value:
                continue
            other = by_id.get(value) or {}
            refs.append(
                {
                    "eventId": event_id,
                    "activityId": activity_id,
                    "fieldKey": field_key,
                    "value": value,
                    "mutual": _ref_value(other, activity_id, field_key) == own_id,
                }
            )
        result[own_id] = refs
    return result


# ---------------------------------------------------------------------------
# State changes (pure functions) and transaction operations
# ---------------------------------------------------------------------------


def new_applicant(
    pre_registration_id: str,
    profile_id: str,
    actor: str,
    source: str,
    context: Dict[str, Any],
    now: Optional[str] = None,
) -> Dict[str, Any]:
    now = now or utc_now_iso()
    status = ApplicantStatus.PRE_REGISTERED.value
    return {
        "preRegistrationId": pre_registration_id,
        "profileId": profile_id,
        "status": status,
        "appliedAt": now,
        "statusUpdatedAt": now,
        "statusUpdatedBy": actor,
        "statusHistory": [_history_entry(status, now, actor, source, context)],
        "activityInputs": {},
        "createdAt": now,
        "updatedAt": now,
    }


def _history_entry(
    status: str, now: str, actor: str, source: str, context: Dict[str, Any]
) -> Dict[str, Any]:
    entry = {"status": status, "at": now, "by": actor, "source": source}
    for key in ("eventId", "activityId", "recordId", "decision", "note"):
        if context.get(key):
            entry[key] = context[key]
    return entry


def with_status(
    applicant: Dict[str, Any],
    target: str,
    actor: str,
    source: str,
    context: Dict[str, Any],
    now: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a copy of the applicant moved to ``target`` (caller checks the transition)."""
    now = now or utc_now_iso()
    updated = copy.deepcopy(applicant)
    updated["prevStatus"] = applicant.get("status")
    updated["status"] = target
    updated["statusUpdatedAt"] = now
    updated["statusUpdatedBy"] = actor
    history = list(updated.get("statusHistory") or [])
    history.append(_history_entry(target, now, actor, source, context))
    updated["statusHistory"] = history[-STATUS_HISTORY_LIMIT:]
    milestone = MILESTONE_FIELDS.get(target)
    if milestone and not updated.get(milestone):
        updated[milestone] = now
    updated["updatedAt"] = now
    return updated


def with_inputs(
    applicant: Dict[str, Any],
    activity_id: str,
    inputs: Dict[str, Any],
    record_id: str,
    now: Optional[str] = None,
) -> Dict[str, Any]:
    now = now or utc_now_iso()
    updated = copy.deepcopy(applicant)
    activity_inputs = dict(updated.get("activityInputs") or {})
    activity_inputs[activity_id] = {
        "inputs": inputs,
        "recordId": record_id,
        "recordedAt": now,
    }
    updated["activityInputs"] = activity_inputs
    updated["updatedAt"] = now
    return updated


def rider_tours_item(tour_id: str, applicant: Dict[str, Any]) -> Dict[str, Any]:
    item = {
        "profileId": applicant["profileId"],
        "tourId": tour_id,
        "status": applicant["status"],
        "preRegistrationId": applicant["preRegistrationId"],
        "updatedAt": applicant.get("updatedAt") or utc_now_iso(),
    }
    if applicant.get("riderId"):
        item["riderId"] = applicant["riderId"]
    for source_field, target_field in RIDER_TOURS_MILESTONES.items():
        if applicant.get(source_field):
            item[target_field] = applicant[source_field]
    return item


def applicant_put_op(
    tour_id: str,
    applicant: Dict[str, Any],
    previous_updated_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Put the applicant; new rows must not exist, updates must be unchanged since read."""
    params: Dict[str, Any] = {
        "TableName": get_tour_table_name("TourApplicant", tour_id),
        "Item": applicant,
    }
    if previous_updated_at is None:
        params["ConditionExpression"] = "attribute_not_exists(preRegistrationId)"
    else:
        params["ConditionExpression"] = "updatedAt = :previousUpdatedAt"
        params["ExpressionAttributeValues"] = {
            ":previousUpdatedAt": previous_updated_at
        }
    return {"Put": params}


def rider_tours_put_op(
    tour_id: str, applicant: Dict[str, Any], create: bool = False
) -> Dict[str, Any]:
    """Put the RiderTours row; on create the profile must not already be on the tour."""
    params: Dict[str, Any] = {
        "TableName": shared_table_name("RIDER_TOURS_TABLE"),
        "Item": rider_tours_item(tour_id, applicant),
    }
    if create:
        params["ConditionExpression"] = "attribute_not_exists(profileId)"
    return {"Put": params}


def tour_rider_put_op(tour_id: str, tour_rider: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "Put": {
            "TableName": get_tour_table_name("TourRider", tour_id),
            "Item": tour_rider,
            "ConditionExpression": "attribute_not_exists(riderId)",
        }
    }


def record_put_op(
    tour_id: str, record: Dict[str, Any], replaces_pending: bool = False
) -> Dict[str, Any]:
    """Put a new activity record, or replace the pending entry of its payment."""
    params: Dict[str, Any] = {
        "TableName": get_tour_table_name("EventActivityLogs", tour_id),
        "Item": record,
        "ConditionExpression": (
            "attribute_not_exists(occurrenceId) AND attribute_not_exists(recordId)"
        ),
    }
    if replaces_pending:
        params["ConditionExpression"] = (
            "#outcome = :pending AND attribute_not_exists(cancelledAt)"
        )
        params["ExpressionAttributeNames"] = {"#outcome": "outcome"}
        params["ExpressionAttributeValues"] = {
            ":pending": EventRecordOutcome.PAYMENT_PENDING.value
        }
    return {"Put": params}


def clear_cancelled_inputs(tour_id: str, record: Dict[str, Any]) -> None:
    """Drop the applicant's input snapshot when its latest input record is cancelled."""
    activity_id = record.get("activityId")
    if not activity_id or not record.get("riderId"):
        return
    try:
        get_tour_table("TourApplicant", tour_id).update_item(
            Key={"preRegistrationId": record["riderId"]},
            UpdateExpression="REMOVE activityInputs.#activityId SET updatedAt = :now",
            ConditionExpression="activityInputs.#activityId.recordId = :recordId",
            ExpressionAttributeNames={"#activityId": activity_id},
            ExpressionAttributeValues={
                ":recordId": record.get("recordId"),
                ":now": utc_now_iso(),
            },
        )
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            != "ConditionalCheckFailedException"
        ):
            raise


# ---------------------------------------------------------------------------
# Response shaping
# ---------------------------------------------------------------------------


def present_applicant(
    applicant: Dict[str, Any],
    profile: Optional[Dict[str, Any]] = None,
    refs: Optional[List[Dict[str, Any]]] = None,
    include_history: bool = True,
) -> Dict[str, Any]:
    result = {
        key: value
        for key, value in applicant.items()
        if include_history or key != "statusHistory"
    }
    result["statusLabel"] = status_label(applicant.get("status"))
    if profile is not None:
        result["name"] = profile.get("name")
        result["email"] = profile.get("email")
        result["personalCode"] = profile.get("personalCode")
        result["missingPersonalCode"] = not profile.get("personalCode")
    if refs is not None:
        result["participantRefs"] = refs
    return result
