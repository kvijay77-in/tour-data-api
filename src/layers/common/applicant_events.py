"""
Recording activities of APPLICANT-scope events (tour registration workflow).

``event_engine.record_activity`` performs the checks shared by both participant
scopes (occurrence ACTIVE, activity window, self-service gate and staff-only
guard) and then hands APPLICANT events to ``record_applicant_activity``.

A record whose activity has an effect is written in one DynamoDB transaction
together with the participant changes (``TourApplicant``, ``RiderTours`` and,
on Rider ID allocation, ``TourRider``), so a record and the participant status
can never disagree. ID counters are advanced before the transaction; a number
left unused by a failed transaction is skipped.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

from dynamodb_utils import (
    get_item,
    get_tour_item,
    query_tour_items,
    transact_write,
    transaction_cancel_reasons,
)
from logger import get_logger
from models import (
    SELF_SERVICE_METHOD,
    ActivityEffect,
    ApplicantStatus,
    EventActivityRecord,
    EventRecordOutcome,
    IdSequenceKind,
    ParticipantScope,
    TourRider,
    TourRiderStatus,
    TourStatus,
    utc_now_iso,
)
from notification_service import notify
from response import error_response, internal_error_response, success_response
import applicant_service
import event_effects
import event_engine
import event_schedule
import id_sequence

logger = get_logger(__name__)

STAFF_METHOD = "MANUAL"
PROFILE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
OPT_OUT_EFFECTS = frozenset(
    {ActivityEffect.NONE.value, ActivityEffect.CAPTURE_INPUT.value}
)


def _bad_request(message: str, field_name: Optional[str] = None) -> Dict[str, Any]:
    details = {"field": field_name} if field_name else None
    return error_response("VALIDATION_ERROR", message, status_code=400, details=details)


def _tour_registration_error(
    tour: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if (
        not tour
        or tour.get("status") != TourStatus.OPEN.value
        or not tour.get("provisionedAt")
    ):
        return error_response(
            "TOUR_NOT_IN_REGISTRATION",
            "Registration activities are only available on a provisioned tour "
            "in OPEN status.",
            status_code=409,
        )
    return None


def _tour_rider_for_profile(tour_id: str, profile_id: str) -> Optional[Dict[str, Any]]:
    items = query_tour_items(
        "TourRider",
        tour_id,
        key_condition_expression="profileId = :profileId",
        expression_values={":profileId": profile_id},
        index_name="ProfileIdIndex",
    )
    return items[0] if items else None


def _target_status(
    effect: str, activity: Dict[str, Any], body: Dict[str, Any]
) -> tuple[Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    """Return ``(targetStatus, decision, error)`` for the activity's effect."""
    if effect == ActivityEffect.SET_STATUS.value:
        decision = body.get("decision")
        options = {
            option.get("value"): option
            for option in activity.get("decisionOptions") or []
        }
        if decision not in options:
            return (
                None,
                None,
                error_response(
                    "VALIDATION_ERROR",
                    "decision must be one of the activity's decision options.",
                    status_code=400,
                    details={"field": "decision", "allowed": sorted(options)},
                ),
            )
        return options[decision]["targetStatus"], decision, None
    if effect == ActivityEffect.WITHDRAW_PARTICIPANT.value:
        return ApplicantStatus.WITHDRAWN.value, None, None
    if effect == ActivityEffect.ALLOCATE_RIDER_ID.value:
        return ApplicantStatus.REGISTERED.value, None, None
    return None, None, None


def _participant_ref_error(
    tour_id: str,
    activity: Dict[str, Any],
    inputs: Dict[str, Any],
    own_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    for ref in event_effects.participant_ref_values(activity, inputs):
        field_path = f"inputs.{ref['key']}"
        if ref["value"] == own_id:
            return error_response(
                "PARTICIPANT_REF_NOT_ELIGIBLE",
                f"{ref['label']} cannot be yourself.",
                status_code=422,
                details={"field": field_path},
            )
        other = applicant_service.get_applicant(tour_id, ref["value"])
        allowed = ref["refAllowedStatuses"]
        if not other or (allowed and other.get("status") not in allowed):
            return error_response(
                "PARTICIPANT_REF_NOT_ELIGIBLE",
                f"{ref['value']} is not an eligible participant for {ref['label']}.",
                status_code=422,
                details={"field": field_path, "allowedStatuses": allowed},
            )
    return None


def _allocate_rider_id(tour_id: str, manual_rider_id: Any) -> str:
    """Issue the Rider ID (manual or next free); raises IdSequenceError."""

    def taken(candidate: str) -> bool:
        return get_tour_item("TourRider", tour_id, {"riderId": candidate}) is not None

    if manual_rider_id is None or manual_rider_id == "":
        return id_sequence.next_free_id(tour_id, IdSequenceKind.RIDER.value, taken)
    rider_config = id_sequence.lock_tour_id_config(tour_id)[IdSequenceKind.RIDER.value]
    id_sequence.validate_manual_id(rider_config, manual_rider_id)
    if taken(manual_rider_id):
        raise id_sequence.IdSequenceError(
            "RIDER_ID_TAKEN", f"Rider ID {manual_rider_id} is already in use."
        )
    return manual_rider_id


def _transaction_error(
    error: ClientError, op_codes: List[tuple[str, str]]
) -> Dict[str, Any]:
    reasons = transaction_cancel_reasons(error)
    for index, reason in enumerate(reasons):
        if reason == "ConditionalCheckFailed" and index < len(op_codes):
            code, message = op_codes[index]
            return error_response(code, message, status_code=409)
    logger.error("Applicant transaction failed: %s", error)
    return internal_error_response("Failed to create activity record")


def _notify_after_commit(
    tour: Dict[str, Any],
    event_definition: Dict[str, Any],
    activity: Dict[str, Any],
    applicant: Dict[str, Any],
    effect: str,
    status_changed: bool,
    actor: str,
) -> None:
    """Send the workflow notifications. ``notify`` never raises."""
    tour_id = tour["tourId"]
    profile_id = applicant.get("profileId")
    profile = get_item("RIDER_PROFILE_TABLE", {"profileId": profile_id}) or {}
    window = (activity.get("closesOn") or "") if activity else ""
    context = {
        "tourId": tour_id,
        "tourName": tour.get("name") or tour_id,
        "eventId": event_definition.get("eventId"),
        "eventName": event_definition.get("eventName"),
        "activityId": activity.get("activityId"),
        "activityName": activity.get("name"),
        "profileId": profile_id,
        "riderName": profile.get("name") or "",
        "preRegistrationId": applicant.get("preRegistrationId"),
        "riderId": applicant.get("riderId") or "",
        "status": applicant.get("status"),
        "statusLabel": applicant_service.status_label(applicant.get("status")),
        "closesOn": window,
    }
    if effect == ActivityEffect.CREATE_PARTICIPANT.value:
        notify(
            "APPLICANT_PRE_REGISTERED", tour_id=tour_id, context=context, actor=actor
        )
        notify(
            "APPLICANT_REVIEW_PENDING", tour_id=tour_id, context=context, actor=actor
        )
    elif effect == ActivityEffect.ALLOCATE_RIDER_ID.value:
        notify("RIDER_ID_ALLOCATED", tour_id=tour_id, context=context, actor=actor)
    elif status_changed:
        notify(
            "REGISTRATION_STATUS_CHANGED", tour_id=tour_id, context=context, actor=actor
        )
    if activity.get("notifyOnRecordRuleId"):
        notify(
            activity["notifyOnRecordRuleId"],
            tour_id=tour_id,
            context=context,
            audience_override=[f"PROFILE#{profile_id}"],
            actor=actor,
        )


def _own_application(
    tour_id: str, profile_id: Optional[str]
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    applicant = applicant_service.get_applicant_by_profile(tour_id, profile_id or "")
    if not applicant:
        return None, error_response(
            "APPLICATION_NOT_FOUND",
            "You have not pre-registered for this tour.",
            status_code=404,
        )
    return applicant, None


def _status_eligibility_error(
    activity: Dict[str, Any], applicant: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    if applicant.get("status") in applicant_service.eligible_statuses(activity):
        return None
    return error_response(
        "PARTICIPANT_STATUS_NOT_ELIGIBLE",
        "This activity is not available for the participant's current status "
        f"({applicant_service.status_label(applicant.get('status'))}).",
        status_code=403,
        details={"status": applicant.get("status")},
    )


def check_self_record_applicant(
    tour_id: str, activity: Dict[str, Any], profile_id: Optional[str]
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """The applicant rules of a rider self-record: ``(applicant, error)``."""
    error = _tour_registration_error(id_sequence.get_tour(tour_id))
    if error:
        return None, error
    applicant, error = _own_application(tour_id, profile_id)
    if error:
        return None, error
    error = _status_eligibility_error(activity, applicant)
    if error:
        return None, error
    return applicant, None


def check_staff_record_applicant(
    tour_id: str, activity: Dict[str, Any], pre_registration_id: str
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """The applicant rules of a staff record: ``(applicant, error)``."""
    error = _tour_registration_error(id_sequence.get_tour(tour_id))
    if error:
        return None, error
    applicant = applicant_service.get_applicant(tour_id, pre_registration_id)
    if not applicant:
        return None, error_response(
            "PARTICIPANT_NOT_FOUND", "Participant not found.", status_code=404
        )
    error = _status_eligibility_error(activity, applicant)
    if error:
        return None, error
    return applicant, None


def self_record_applicants(
    tour_id: str, activity: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Every applicant who passes the rules of ``check_self_record_applicant``."""
    if _tour_registration_error(id_sequence.get_tour(tour_id)):
        return []
    return [
        applicant
        for applicant in applicant_service.all_applicants(tour_id)
        if not _status_eligibility_error(activity, applicant)
    ]


def payment_completion(
    tour_id: str,
    event_definition: Dict[str, Any],
    activity: Dict[str, Any],
    applicant: Optional[Dict[str, Any]],
    record: Dict[str, Any],
    replaces_pending: bool = False,
) -> Tuple[List[Dict[str, Any]], Callable[[], None], bool]:
    """Transaction items of a paid applicant activity.

    Adds ``statusBefore``/``statusAfter`` to ``record`` and returns
    ``(items, after_commit, status_not_applied)``. The status changes only when
    the transition table still allows it.
    """
    actor = record["scannedBy"]
    target = (activity.get("payment") or {}).get("onSuccessStatus")
    current = (applicant or {}).get("status")
    applies = bool(target) and applicant_service.can_transition(current or "", target)
    updated = applicant
    if current:
        record["statusBefore"] = current
    if applies:
        record["statusAfter"] = target
        updated = applicant_service.with_status(
            applicant,
            target,
            actor,
            record["method"],
            {key: record[key] for key in ("eventId", "activityId", "recordId")},
            record["timestamp"],
        )
    items = [applicant_service.record_put_op(tour_id, record, replaces_pending)]
    if applies:
        items.append(
            applicant_service.applicant_put_op(
                tour_id, updated, applicant.get("updatedAt")
            )
        )
        items.append(applicant_service.rider_tours_put_op(tour_id, updated))

    def after_commit() -> None:
        if not updated:
            return
        _notify_after_commit(
            id_sequence.get_tour(tour_id) or {"tourId": tour_id},
            event_definition,
            activity,
            updated,
            event_effects.effect_of(activity),
            applies,
            actor,
        )

    return items, after_commit, bool(target) and not applies


def record_applicant_activity(  # pylint: disable=too-many-arguments,too-many-locals
    event: Dict[str, Any],
    *,
    tour_id: str,
    event_definition: Dict[str, Any],
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
    body: Dict[str, Any],
    participant_id: Optional[str],
    recorded_by: str,
    self_service: bool,
    caller_profile_id: Optional[str],
) -> Dict[str, Any]:
    """Record an activity of an APPLICANT-scope event and apply its effect."""
    del event  # identity is already resolved by the caller
    tour = id_sequence.get_tour(tour_id)
    tour_error = _tour_registration_error(tour)
    if tour_error:
        return tour_error

    activity_id = activity["activityId"]
    effect = event_effects.effect_of(activity)
    creating = effect == ActivityEffect.CREATE_PARTICIPANT.value

    if not self_service and (
        body.get("method") != STAFF_METHOD or body.get("typeCode")
    ):
        return _bad_request(
            "Registration activities accept only MANUAL staff records without typeCode.",
            "method",
        )
    outcome = body.get("outcome", EventRecordOutcome.COMPLETED.value)
    if outcome not in {item.value for item in EventRecordOutcome}:
        return _bad_request("outcome must be COMPLETED or OPTED_OUT", "outcome")
    if outcome == EventRecordOutcome.OPTED_OUT.value and (
        effect not in OPT_OUT_EFFECTS or not activity.get("allowOptOut", False)
    ):
        return _bad_request("This activity does not allow opt-out.", "outcome")

    # --- participant -------------------------------------------------------
    applicant: Optional[Dict[str, Any]] = None
    if creating:
        profile_id = caller_profile_id if self_service else body.get("profileId")
        if not isinstance(profile_id, str) or not PROFILE_ID_PATTERN.match(profile_id):
            return _bad_request("profileId is required to pre-register.", "profileId")
        existing = applicant_service.get_applicant_by_profile(tour_id, profile_id)
        if existing or _tour_rider_for_profile(tour_id, profile_id):
            return error_response(
                "ALREADY_APPLIED",
                "This rider has already applied for the tour.",
                status_code=409,
                details={
                    "preRegistrationId": (existing or {}).get("preRegistrationId")
                },
            )
        profile = get_item("RIDER_PROFILE_TABLE", {"profileId": profile_id})
        if not profile:
            return error_response(
                "PROFILE_NOT_FOUND", "Rider profile not found.", status_code=404
            )
    else:
        if self_service:
            applicant, application_error = _own_application(tour_id, caller_profile_id)
            if application_error:
                return application_error
        else:
            if not participant_id:
                return _bad_request("participantId is required.", "participantId")
            applicant = applicant_service.get_applicant(tour_id, participant_id)
            if not applicant:
                return error_response(
                    "PARTICIPANT_NOT_FOUND", "Participant not found.", status_code=404
                )
        status_error = _status_eligibility_error(activity, applicant)
        if status_error:
            return status_error
        profile_id = applicant["profileId"]

    status_before = applicant.get("status") if applicant else None
    target, decision, target_error = _target_status(effect, activity, body)
    if target_error:
        return target_error
    if target and not applicant_service.can_transition(status_before or "", target):
        return error_response(
            "INVALID_STATUS_TRANSITION",
            f"Cannot change status from {status_before} to {target}.",
            status_code=409,
            details={"from": status_before, "to": target},
        )

    # --- inputs, variants and record rules ---------------------------------
    try:
        inputs = event_effects.validate_inputs(
            activity,
            event_schedule.override_for(occurrence, activity_id),
            body.get("inputs"),
        )
    except event_effects.InputError as exc:
        return error_response(
            exc.code, exc.message, status_code=422, details=exc.details
        )
    own_id = applicant.get("preRegistrationId") if applicant else None
    ref_error = _participant_ref_error(tour_id, activity, inputs, own_id)
    if ref_error:
        return ref_error

    variant_err = event_engine.variant_error(activity, body, outcome, self_service)
    if variant_err:
        return variant_err
    if not creating:
        records = event_engine.occurrence_records(tour_id, occurrence["occurrenceId"])
        rule_error = event_engine.record_rules_error(
            event_definition, occurrence, activity, records, own_id
        )
        if rule_error:
            return rule_error

    # --- issue IDs ---------------------------------------------------------
    allocated_rider_id = None
    try:
        if creating:
            own_id = id_sequence.next_id(tour_id, IdSequenceKind.PRE_REGISTRATION.value)
        if effect == ActivityEffect.ALLOCATE_RIDER_ID.value:
            allocated_rider_id = _allocate_rider_id(tour_id, body.get("manualRiderId"))
    except id_sequence.IdSequenceError as exc:
        return error_response(exc.code, exc.message, status_code=exc.status_code)

    # --- build items -------------------------------------------------------
    now = utc_now_iso()
    record_id = f"{own_id}#{activity_id}#{body['timestamp']}"
    source = SELF_SERVICE_METHOD if self_service else STAFF_METHOD
    context = {
        "eventId": event_definition.get("eventId"),
        "activityId": activity_id,
        "recordId": record_id,
        "decision": decision,
        "note": body.get("note") if isinstance(body.get("note"), str) else None,
    }
    if creating:
        updated = applicant_service.new_applicant(
            own_id, profile_id, recorded_by, source, context, now
        )
    else:
        updated = applicant
        if target:
            updated = applicant_service.with_status(
                updated, target, recorded_by, source, context, now
            )
    if allocated_rider_id:
        updated = dict(updated)
        updated["riderId"] = allocated_rider_id
        updated["riderIdAllocatedAt"] = now
        updated["riderIdAllocatedBy"] = recorded_by
    if inputs:
        updated = applicant_service.with_inputs(
            updated, activity_id, inputs, record_id, now
        )

    record = EventActivityRecord(
        occurrenceId=occurrence["occurrenceId"],
        recordId=record_id,
        eventId=event_definition["eventId"],
        activityId=activity_id,
        activityName=activity.get("name"),
        riderId=own_id,
        scannedBy=recorded_by,
        timestamp=body["timestamp"],
        method=source,
        outcome=EventRecordOutcome(outcome),
        variantSelected=body.get("variantSelected"),
        syncedAt=now,
        participantType=ParticipantScope.APPLICANT.value,
        decision=decision,
        inputs=inputs or None,
        statusBefore=status_before,
        statusAfter=updated.get("status") if (creating or target) else None,
        allocatedRiderId=allocated_rider_id,
    ).to_dict()

    ops = [applicant_service.record_put_op(tour_id, record)]
    op_codes = [
        ("DUPLICATE_ACTIVITY_RECORD", "Activity already recorded for this participant.")
    ]
    if updated is not applicant:
        ops.append(
            applicant_service.applicant_put_op(
                tour_id, updated, None if creating else applicant.get("updatedAt")
            )
        )
        op_codes.append(
            (
                "APPLICANT_STATUS_CHANGED",
                "The participant was changed by someone else; reload and try again.",
            )
        )
    if creating or target:
        ops.append(
            applicant_service.rider_tours_put_op(tour_id, updated, create=creating)
        )
        op_codes.append(
            ("ALREADY_APPLIED", "This rider has already applied for the tour.")
        )
    if allocated_rider_id:
        profile = get_item("RIDER_PROFILE_TABLE", {"profileId": profile_id}) or {}
        tour_rider = TourRider(
            riderId=allocated_rider_id,
            profileId=profile_id,
            status=TourRiderStatus.REGISTERED,
            qrCodeData=profile.get("personalCode"),
            preRegistrationId=own_id,
            registeredAt=now,
            createdAt=now,
            updatedAt=now,
        ).to_dict()
        ops.append(applicant_service.tour_rider_put_op(tour_id, tour_rider))
        op_codes.append(
            ("RIDER_ID_TAKEN", f"Rider ID {allocated_rider_id} is already in use.")
        )

    try:
        transact_write(ops)
    except ClientError as exc:
        return _transaction_error(exc, op_codes)

    _notify_after_commit(
        tour,
        event_definition,
        activity,
        updated,
        effect,
        bool(target),
        recorded_by,
    )
    response = dict(record)
    response["participantId"] = own_id
    response["participant"] = applicant_service.present_applicant(
        updated, include_history=False
    )
    return success_response(response, status_code=201)
