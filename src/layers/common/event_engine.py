"""Shared event engine, hotel, and tour-user helpers."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass, fields as dataclass_fields
from datetime import date as calendar_date, timedelta
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError

from dynamodb_utils import (
    batch_get_items,
    get_item,
    get_table,
    get_tour_item,
    get_tour_table,
    get_tour_table_name,
    put_tour_item,
    query_items,
    query_tour_items,
    scan_tour_items,
    tour_query_has_match,
    transact_write,
    transaction_cancel_reasons,
)
from models import (
    ActivityDefinition,
    ActivityEffect,
    ApplicantStatus,
    ActivityOverride,
    BaggageStatus,
    EventActivityRecord,
    EventDefinition,
    EventOccurrence,
    EventOccurrenceStatus,
    EventRecordOutcome,
    EventType,
    Hotel,
    SELF_SERVICE_METHOD,
    HotelUploadStatus,
    PAYMENT_METHOD,
    ParticipantScope,
    RoomAllocation,
    TourRiderStatus,
    UserRole,
    utc_now_iso,
    utc_today_iso,
)
from response import (
    bad_request_response,
    error_response,
    internal_error_response,
    not_modified_response,
    success_response,
)
from validation import (
    ValidationError,
    build_emergency_contact_from_profile,
    validate_activity_id,
    validate_allowed_type_codes,
    validate_cognito_user_id,
    validate_event_id,
    validate_event_occurrence_status,
    validate_event_type,
    validate_hotel_id,
    validate_iso_date,
    validate_iso_datetime,
    validate_occurrence_id,
    validate_required_fields,
    validate_rider_id,
    validate_sharing_with,
    validate_tour_id,
    validate_upload_id,
    validate_variant_options,
)
from logger import get_logger
from notification_service import notify
from self_service_policy import activity_self_service_allowed, is_staff_only_effect
from rbac import Permission, get_user_permissions
from rider_identity import (
    is_rider_caller,
    require_own_participant_data,
    resolve_caller_applicant,
    resolve_caller_tour_rider,
    rider_not_in_tour_response,
)
import applicant_service
import event_effects
import event_payments
import event_registration
import event_schedule

logger = get_logger(__name__)
s3_client = boto3.client("s3")
cognito_client = boto3.client("cognito-idp")

# Occurrences of SINGLE events carry no date in their key, because their dates move
# with the event dates: ``dateSeq = SINGLE#<seq>``.
SINGLE_KEY_PART = EventType.SINGLE.value
CLOSED_OCCURRENCE_STATUSES = frozenset(
    {EventOccurrenceStatus.COMPLETED.value, EventOccurrenceStatus.CANCELLED.value}
)


def parse_body(
    event: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Parse a JSON body and return (body, error_response)."""
    raw_body = event.get("body") or "{}"
    if isinstance(raw_body, dict):
        return raw_body, None
    try:
        return json.loads(raw_body), None
    except json.JSONDecodeError:
        return None, bad_request_response("Invalid JSON in request body")


def get_claim(event: Dict[str, Any], key: str, default: str = "") -> str:
    return (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
        .get(key, default)
    )


def _get_enabled_id_code_types() -> Dict[str, Dict[str, Any]]:
    items = query_items(
        table_name_env="APP_CONFIG_TABLE",
        key_condition_expression="configType = :configType",
        expression_values={":configType": "ID_CODE_TYPE"},
    )
    result: Dict[str, Dict[str, Any]] = {}
    for item in items:
        if item.get("enabled") is True:
            result[str(item.get("configId"))] = item
    return result


def _validate_allowed_type_codes_exist(allowed_type_codes: List[str]) -> None:
    enabled_codes = _get_enabled_id_code_types()
    for code in allowed_type_codes:
        if code not in enabled_codes:
            raise ValidationError(
                f"Unknown or disabled ID code type: {code}",
                {"field": "allowedTypeCodes", "value": code},
            )


def _retain_model_fields(item: Dict[str, Any], model: Any) -> Dict[str, Any]:
    """Return only fields declared by the model, ignoring unknown stored keys."""
    allowed_fields = {field.name for field in dataclass_fields(model)}
    return {key: value for key, value in item.items() if key in allowed_fields}


def _present_event_definition(
    item: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Normalise a stored event definition for use and output."""
    if item is None:
        return None
    item = _retain_model_fields(item, EventDefinition)
    item["registrationEnabled"] = item.get("registrationEnabled") is True
    item["selfServiceAllowed"] = item.get("selfServiceAllowed") is True
    item["participantScope"] = event_effects.scope_of(item)
    item["activities"] = [
        (
            _retain_model_fields(activity, ActivityDefinition)
            if isinstance(activity, dict)
            else activity
        )
        for activity in item.get("activities") or []
    ]
    return item


def _present_occurrence(item: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Normalise a stored occurrence (and its activity overrides) for use and output."""
    if item is None:
        return None
    item = _retain_model_fields(item, EventOccurrence)
    # Occurrences created before start/end dates existed are one-day windows.
    item["startDate"], item["endDate"] = event_schedule.occurrence_window(item)
    item["activityOverrides"] = [
        (
            _retain_model_fields(override, ActivityOverride)
            if isinstance(override, dict)
            else override
        )
        for override in item.get("activityOverrides") or []
    ]
    return item


def _get_event_definition(tour_id: str, event_id: str) -> Optional[Dict[str, Any]]:
    return _present_event_definition(
        get_tour_item("Event", tour_id, {"eventId": event_id})
    )


def _get_occurrence(
    tour_id: str, event_id: str, occurrence_id: str
) -> Optional[Dict[str, Any]]:
    parts = occurrence_id.split("#", 1)
    if len(parts) != 2:
        return None
    return _present_occurrence(
        get_tour_item(
            "EventOccurrence", tour_id, {"eventId": event_id, "dateSeq": parts[1]}
        )
    )


def _optional_bool(body: Dict[str, Any], field_name: str) -> Optional[bool]:
    """Return a bool or None for an optional flag; any other value is a validation error."""
    value = body.get(field_name)
    if value is None or isinstance(value, bool):
        return value
    raise ValidationError(
        f"{field_name} must be true, false or null",
        {"field": field_name, "value": value},
    )


def _required_bool(
    body: Dict[str, Any], field_name: str, default: bool = False
) -> bool:
    """Return a bool flag (missing -> default); any non-bool value is a validation error."""
    if field_name not in body:
        return default
    value = body.get(field_name)
    if not isinstance(value, bool):
        raise ValidationError(
            f"{field_name} must be true or false", {"field": field_name, "value": value}
        )
    return value


def _find_override(
    occurrence: Dict[str, Any], activity_id: str
) -> Optional[Dict[str, Any]]:
    for override in occurrence.get("activityOverrides", []) or []:
        if override.get("activityId") == activity_id:
            return override
    return None


def _activity_self_service(
    event_definition: Dict[str, Any],
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
) -> bool:
    return activity_self_service_allowed(
        event_definition,
        activity,
        occurrence,
        _find_override(occurrence, activity.get("activityId")),
    )


def _get_activity(
    event_definition: Dict[str, Any], activity_id: str
) -> Optional[Dict[str, Any]]:
    for activity in event_definition.get("activities", []):
        if activity.get("activityId") == activity_id:
            return activity
    return None


def _event_etag(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _normalise_activity(
    activity: Dict[str, Any],
    scope: str = "TOUR_RIDER",
    index: int = 0,
) -> ActivityDefinition:
    if not isinstance(activity, dict):
        raise ValidationError(
            "activity must be an object", {"field": f"activities[{index}]"}
        )
    validate_required_fields(activity, ["activityId", "name", "sequenceNo"])
    validate_activity_id(activity["activityId"])
    validate_allowed_type_codes(activity.get("allowedTypeCodes", []))
    validate_variant_options(activity.get("variantOptions", []))

    prerequisite_ids = activity.get("prerequisiteActivityIds") or []
    if not isinstance(prerequisite_ids, list):
        raise ValidationError(
            "prerequisiteActivityIds must be a list",
            {"field": "prerequisiteActivityIds"},
        )
    for prerequisite_id in prerequisite_ids:
        validate_activity_id(prerequisite_id)

    extensions = event_effects.normalise_activity_extensions(activity, scope, index)
    self_service_allowed = _optional_bool(activity, "selfServiceAllowed")
    if event_payments.requires_payment(extensions):
        self_service_allowed = True

    return ActivityDefinition(
        activityId=activity["activityId"],
        name=activity["name"],
        sequenceNo=int(activity["sequenceNo"]),
        enabled=bool(activity.get("enabled", True)),
        mandatory=bool(activity.get("mandatory", False)),
        allowedTypeCodes=activity.get("allowedTypeCodes", []) or [],
        allowOptOut=bool(activity.get("allowOptOut", False)),
        prerequisiteActivityIds=prerequisite_ids,
        restrictToAssignedUsers=bool(activity.get("restrictToAssignedUsers", True)),
        variantOptions=activity.get("variantOptions", []) or [],
        notes=activity.get("notes", "") or "",
        selfServiceAllowed=self_service_allowed,
        **extensions,
    )


def _validate_activities(
    activities: Any, scope: str = "TOUR_RIDER"
) -> List[ActivityDefinition]:
    if not isinstance(activities, list) or not activities:
        raise ValidationError(
            "activities must be a non-empty list",
            {"field": "activities", "value": activities},
        )

    normalized = [
        _normalise_activity(activity, scope, index)
        for index, activity in enumerate(activities)
    ]
    activity_ids = [activity.activityId for activity in normalized]
    if len(activity_ids) != len(set(activity_ids)):
        raise ValidationError(
            "Duplicate activityId found in activities", {"field": "activities"}
        )

    sequence_numbers = [activity.sequenceNo for activity in normalized]
    if sequence_numbers != sorted(sequence_numbers):
        raise ValidationError(
            "activities must be ordered by ascending sequenceNo",
            {"field": "activities"},
        )

    known_ids = set(activity_ids)
    for activity in normalized:
        unknown = [
            item for item in activity.prerequisiteActivityIds if item not in known_ids
        ]
        if unknown:
            raise ValidationError(
                f"Activity {activity.activityId} has unknown prerequisiteActivityIds",
                {"field": "prerequisiteActivityIds", "value": unknown},
            )

    return normalized


def _payment_rule_response(error: event_payments.PaymentRuleError) -> Dict[str, Any]:
    return error_response(
        error.code, error.message, status_code=error.status_code, details=error.details
    )


def _scan_records_for_occurrence(
    tour_id: str, occurrence_id: str
) -> List[Dict[str, Any]]:
    return query_tour_items(
        "EventActivityLogs",
        tour_id,
        key_condition_expression="occurrenceId = :occurrenceId",
        expression_values={":occurrenceId": occurrence_id},
    )


def _is_payment_pending(record: Dict[str, Any]) -> bool:
    return record.get("outcome") == EventRecordOutcome.PAYMENT_PENDING.value


def _counted_records(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Records that count as done: not cancelled and not a pending payment."""
    return [
        record
        for record in records
        if not record.get("cancelledAt") and not _is_payment_pending(record)
    ]


def _pending_payment_records(
    records: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Entries of payments that have not succeeded."""
    return [
        record
        for record in records
        if not record.get("cancelledAt") and _is_payment_pending(record)
    ]


def _can_view_payments(event: Dict[str, Any]) -> bool:
    return Permission.PAYMENT_VIEW in get_user_permissions(event)


def occurrence_records(tour_id: str, occurrence_id: str) -> List[Dict[str, Any]]:
    """Activity records of an occurrence that count as done."""
    return _counted_records(_scan_records_for_occurrence(tour_id, occurrence_id))


def _effective_allowed_type_codes(
    event_definition: Dict[str, Any],
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
) -> List[str]:
    allowed_type_codes = (
        activity.get("allowedTypeCodes")
        or event_definition.get("defaultAllowedTypeCodes")
        or []
    )
    for override in occurrence.get("activityOverrides", []) or []:
        if (
            override.get("activityId") == activity.get("activityId")
            and override.get("allowedTypeCodes") is not None
        ):
            allowed_type_codes = override.get("allowedTypeCodes") or []
            break
    return allowed_type_codes


def _effective_activity_enabled(
    occurrence: Dict[str, Any], activity: Dict[str, Any]
) -> bool:
    enabled = bool(activity.get("enabled", True))
    for override in occurrence.get("activityOverrides", []) or []:
        if (
            override.get("activityId") == activity.get("activityId")
            and override.get("enabled") is not None
        ):
            return bool(override.get("enabled"))
    return enabled


def _is_activity_skipped_by_organizer(
    occurrence: Dict[str, Any], activity_id: str
) -> bool:
    for override in occurrence.get("activityOverrides", []) or []:
        if (
            override.get("activityId") == activity_id
            and override.get("skipped") is True
        ):
            return True
    return False


def _validate_notification_config(config: Dict[str, Any] | None) -> Dict[str, Any]:
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise ValidationError(
            "notificationConfig must be an object", {"field": "notificationConfig"}
        )
    validated = dict(config)
    bool_fields = ("completionNotifyEnabled", "reminderEnabled")
    for field in bool_fields:
        if field in validated and not isinstance(validated[field], bool):
            raise ValidationError(
                f"{field} must be boolean", {"field": f"notificationConfig.{field}"}
            )
    for field in ("completionRuleId", "reminderRuleId"):
        if (
            field in validated
            and validated[field] is not None
            and (not isinstance(validated[field], str) or not validated[field].strip())
        ):
            raise ValidationError(
                f"{field} must be a non-empty string",
                {"field": f"notificationConfig.{field}"},
            )
    return validated


def _load_user_assignment(tour_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    return get_tour_item("User", tour_id, {"userId": user_id})


def _is_baggage_event(event_definition: Dict[str, Any]) -> bool:
    event_id = str(event_definition.get("eventId", ""))
    return "BAG" in event_id


def _check_event_scan_access(
    event: Dict[str, Any],
    tour_id: str,
    event_definition: Dict[str, Any],
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
    rider_id: str,
) -> Optional[Dict[str, Any]]:
    user_id = get_claim(event, "sub")
    if not user_id:
        return error_response("FORBIDDEN", "User identity missing.", status_code=403)

    user_record = _load_user_assignment(tour_id, user_id)
    if not user_record:
        return error_response(
            "RIDER_NOT_ASSIGNED",
            "You are not assigned to this event today.",
            status_code=403,
        )

    if activity.get("restrictToAssignedUsers", True):
        assignments = user_record.get("eventAssignments") or []
        assignment_match = False
        for assignment in assignments:
            if assignment.get("eventId") != occurrence.get("eventId"):
                continue
            dates = assignment.get("dates")
            if dates == "ALL" or dates == ["ALL"]:
                assignment_match = True
                break
            if isinstance(dates, list) and occurrence.get("date") in dates:
                assignment_match = True
                break
        if assignments and not assignment_match:
            return error_response(
                "RIDER_NOT_ASSIGNED",
                "You are not assigned to this event today.",
                status_code=403,
            )

    assigned_activity_ids = user_record.get("assignedActivityIds") or []
    if (
        assigned_activity_ids
        and activity.get("activityId") not in assigned_activity_ids
    ):
        return error_response(
            "RIDER_NOT_ASSIGNED",
            "You are not assigned to this event today.",
            status_code=403,
        )

    if _is_baggage_event(event_definition) and user_record.get("hotelId"):
        rider_allocation = get_tour_item(
            "RoomAllocation",
            tour_id,
            {"stayDate": occurrence.get("date"), "riderId": rider_id},
        )
        if not rider_allocation or rider_allocation.get("hotelId") != user_record.get(
            "hotelId"
        ):
            return error_response(
                "HOTEL_MISMATCH",
                "This rider is not staying at your assigned hotel tonight.",
                status_code=403,
            )

    return None


def _event_occurrences(
    tour_id: str, event_id: str, consistent_read: bool = False
) -> List[Dict[str, Any]]:
    return [
        _present_occurrence(item)
        for item in query_tour_items(
            "EventOccurrence",
            tour_id,
            key_condition_expression="eventId = :eventId",
            expression_values={":eventId": event_id},
            consistent_read=consistent_read,
        )
    ]


def _is_single(event_definition: Dict[str, Any]) -> bool:
    return event_definition.get("eventType") == EventType.SINGLE.value


def _differs_from_event_dates(
    start: str, end: str, event_definition: Dict[str, Any]
) -> bool:
    event_start = event_definition.get("startDate")
    event_end = event_definition.get("endDate")
    return bool(
        (event_start and start != event_start) or (event_end and end != event_end)
    )


def _has_live_occurrence(tour_id: str, event_id: str) -> bool:
    """Whether the event has an occurrence that is not cancelled."""
    return any(
        occurrence.get("status") != EventOccurrenceStatus.CANCELLED.value
        for occurrence in _event_occurrences(tour_id, event_id, consistent_read=True)
    )


def _single_occurrence_exists_error() -> Dict[str, Any]:
    return error_response(
        "SINGLE_OCCURRENCE_EXISTS",
        "This event already has its occurrence. A single event can have only one.",
        status_code=409,
    )


def _single_conversion_error(
    occurrences: List[Dict[str, Any]], event_definition: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Why a REPEATING event with these occurrences cannot become SINGLE."""
    live = [
        occurrence
        for occurrence in occurrences
        if occurrence.get("status") != EventOccurrenceStatus.CANCELLED.value
    ]
    message = None
    if len(live) > 1:
        message = (
            "This event has more than one occurrence, so it cannot be changed "
            "to a single event."
        )
    elif live and not live[0]["dateSeq"].startswith(f"{SINGLE_KEY_PART}#"):
        # A dated key would go stale when the event dates move.
        if live[0].get("status") not in CLOSED_OCCURRENCE_STATUSES:
            message = (
                "This event has an occurrence created while it was repeating. "
                "Cancel that occurrence, change the event type, then create the "
                "occurrence again."
            )
        elif _differs_from_event_dates(
            live[0]["startDate"], live[0]["endDate"], event_definition
        ):
            message = (
                "This event has a completed occurrence with different dates, so "
                "it cannot be changed to a single event."
            )
    if not message:
        return None
    return error_response("EVENT_TYPE_LOCKED", message, status_code=409)


def _move_occurrence(
    occurrence: Dict[str, Any], start: str, end: str
) -> Dict[str, Any]:
    """The occurrence on new dates, keeping its key.

    Activity override window dates that no longer fit are removed, so the activity
    follows the occurrence again.
    """
    overrides = []
    for override in occurrence.get("activityOverrides") or []:
        kept = {
            key: value
            for key, value in override.items()
            if not (
                key in ("opensOn", "closesOn") and value and not start <= value <= end
            )
        }
        if any(kept.get(field) is not None for field in OVERRIDE_FIELDS):
            overrides.append(kept)
    return {
        **occurrence,
        "startDate": start,
        "date": start,
        "endDate": end,
        "activityOverrides": overrides,
    }


def _occurrences_to_move(
    occurrences: List[Dict[str, Any]], event_definition: Dict[str, Any]
) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """``(before, after)`` of open occurrences whose dates differ from the event's."""
    moves = []
    for occurrence in occurrences:
        if occurrence.get("status") in CLOSED_OCCURRENCE_STATUSES:
            continue
        start = event_definition.get("startDate") or occurrence["startDate"]
        end = event_definition.get("endDate") or occurrence["endDate"]
        if (start, end) != (occurrence["startDate"], occurrence["endDate"]):
            moves.append((occurrence, _move_occurrence(occurrence, start, end)))
    return moves


def _has_participant_activity(
    tour_id: str,
    event_definition: Dict[str, Any],
    occurrences: List[Dict[str, Any]],
) -> bool:
    """Whether anyone is registered or has an activity entry on any occurrence.

    Pending payment entries count; cancelled entries do not.
    """
    check_registrations = (
        not event_effects.is_applicant_event(event_definition)
        and event_definition.get("registrationEnabled") is True
    )
    for occurrence in occurrences:
        occurrence_id = occurrence["occurrenceId"]
        if check_registrations and event_registration.has_registrations(
            tour_id, occurrence_id
        ):
            return True
        if tour_query_has_match(
            "EventActivityLogs",
            tour_id,
            "occurrenceId = :occurrenceId",
            {":occurrenceId": occurrence_id},
            filter_expression="attribute_not_exists(cancelledAt)",
        ):
            return True
    return False


def _moved_occurrence_op(
    tour_id: str, before: Dict[str, Any], after: Dict[str, Any]
) -> Dict[str, Any]:
    """Put a moved occurrence unless it changed since it was read."""
    read = before.get("updatedAt")
    unchanged = "updatedAt = :read" if read else "attribute_not_exists(updatedAt)"
    values = {":status": before.get("status")}
    if read:
        values[":read"] = read
    return {
        "Put": {
            "TableName": get_tour_table_name("EventOccurrence", tour_id),
            "Item": after,
            "ConditionExpression": f"#status = :status AND {unchanged}",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": values,
        }
    }


def _window_inside_event(
    occurrence: Dict[str, Any], event_definition: Dict[str, Any]
) -> bool:
    start, end = event_schedule.occurrence_window(occurrence)
    event_start = event_definition.get("startDate")
    event_end = event_definition.get("endDate")
    return (not event_start or start >= event_start) and (
        not event_end or end <= event_end
    )


def _validate_notify_rule_ids(activities: List[Dict[str, Any]]) -> None:
    """Every notifyOnRecordRuleId must name an existing notification rule."""
    if not os.environ.get("NOTIFICATION_RULE_TABLE"):
        return
    for index, activity in enumerate(activities):
        rule_id = activity.get("notifyOnRecordRuleId")
        if rule_id and not get_item("NOTIFICATION_RULE_TABLE", {"ruleId": rule_id}):
            raise ValidationError(
                f"Notification rule {rule_id} does not exist",
                {
                    "field": f"activities[{index}].notifyOnRecordRuleId",
                    "value": rule_id,
                },
            )


def list_events(event: Dict[str, Any]) -> Dict[str, Any]:
    tour_id = (event.get("pathParameters") or {}).get("tourId")
    if not tour_id:
        return bad_request_response("tourId is required in path")
    try:
        validate_tour_id(tour_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)
    items = sorted(
        (_present_event_definition(item) for item in scan_tour_items("Event", tour_id)),
        key=lambda item: item.get("eventId", ""),
    )
    return success_response({"items": items})


def get_event_definition_response(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    if not tour_id or not event_id:
        return bad_request_response("tourId and eventId are required in path")
    try:
        validate_tour_id(tour_id)
        validate_event_id(event_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)
    item = _get_event_definition(tour_id, event_id)
    if not item:
        return error_response("EVENT_NOT_FOUND", "Event not found.", status_code=404)
    return success_response(item)


def create_event_definition(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    if not tour_id:
        return bad_request_response("tourId is required in path")
    body, err = parse_body(event)
    if err:
        return err
    try:
        validate_tour_id(tour_id)
        validate_required_fields(
            body,
            [
                "eventId",
                "eventName",
                "eventType",
                "location",
                "sequenceEnforced",
                "defaultAllowedTypeCodes",
                "activities",
                "startDate",
                "endDate",
            ],
        )
        validate_event_id(body["eventId"])
        validate_event_type(body["eventType"])
        scope = event_effects.validate_scope(body.get("participantScope"))
        start_date = event_schedule.optional_date(body, "startDate")
        end_date = event_schedule.optional_date(body, "endDate")
        validate_allowed_type_codes(body.get("defaultAllowedTypeCodes"))
        _validate_allowed_type_codes_exist(body.get("defaultAllowedTypeCodes") or [])
        activities = _validate_activities(body["activities"], scope)
        notification_config = _validate_notification_config(
            body.get("notificationConfig")
        )
        for activity in activities:
            _validate_allowed_type_codes_exist(activity.allowedTypeCodes)
        registration_enabled = _required_bool(body, "registrationEnabled")
        self_service_allowed = _required_bool(body, "selfServiceAllowed")
        item = EventDefinition(
            eventId=body["eventId"],
            eventName=body["eventName"],
            eventType=EventType(body["eventType"]),
            location=body["location"],
            sequenceEnforced=bool(body["sequenceEnforced"]),
            defaultAllowedTypeCodes=body.get("defaultAllowedTypeCodes") or [],
            registrationEnabled=registration_enabled,
            selfServiceAllowed=self_service_allowed,
            notificationConfig=notification_config or None,
            activities=activities,
            participantScope=scope,
            startDate=start_date,
            endDate=end_date,
            updatedBy=get_claim(event, "sub"),
        ).to_dict()
        event_effects.validate_definition_rules(item)
        _validate_notify_rule_ids(item["activities"])
        event_payments.check_amount_limit(item["activities"], [])
    except ValidationError as exc:
        return error_response(
            "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
        )
    except event_payments.PaymentRuleError as exc:
        return _payment_rule_response(exc)

    try:
        put_tour_item(
            "Event",
            tour_id,
            item=item,
            condition_expression="attribute_not_exists(eventId)",
        )
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        ):
            return error_response(
                "EVENT_ALREADY_EXISTS",
                "A event with this ID already exists.",
                status_code=409,
            )
        return internal_error_response("Failed to create event")

    return success_response(item, status_code=201)


def update_event_definition(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    if not tour_id or not event_id:
        return bad_request_response("tourId and eventId are required in path")
    body, err = parse_body(event)
    if err:
        return err
    try:
        validate_tour_id(tour_id)
        validate_event_id(event_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)

    existing = _get_event_definition(tour_id, event_id)
    if not existing:
        return error_response("EVENT_NOT_FOUND", "Event not found.", status_code=404)

    updated = dict(existing)
    scope = event_effects.scope_of(existing)
    try:
        if "participantScope" in body:
            new_scope = event_effects.validate_scope(body["participantScope"])
            if new_scope != scope and _event_occurrences(tour_id, event_id):
                return error_response(
                    "SCOPE_LOCKED",
                    "participantScope cannot change once the event has occurrences.",
                    status_code=409,
                )
            scope = new_scope
            updated["participantScope"] = scope
        for field in ("startDate", "endDate"):
            if field in body:
                value = event_schedule.optional_date(body, field)
                if value is None:
                    raise ValidationError(
                        f"{field} cannot be cleared", {"field": field}
                    )
                updated[field] = value
        if "eventType" in body:
            validate_event_type(body["eventType"])
            updated["eventType"] = body["eventType"]
        if "defaultAllowedTypeCodes" in body:
            validate_allowed_type_codes(body["defaultAllowedTypeCodes"])
            _validate_allowed_type_codes_exist(body["defaultAllowedTypeCodes"] or [])
            updated["defaultAllowedTypeCodes"] = (
                body.get("defaultAllowedTypeCodes") or []
            )
        if "activities" in body:
            activities = _validate_activities(body["activities"], scope)
            for activity in activities:
                _validate_allowed_type_codes_exist(activity.allowedTypeCodes)
            updated["activities"] = [activity.to_dict() for activity in activities]
        elif "participantScope" in body:
            # Re-check the stored activities against the (possibly new) scope.
            _validate_activities(updated.get("activities") or [], scope)
        if "notificationConfig" in body:
            updated["notificationConfig"] = (
                _validate_notification_config(body.get("notificationConfig")) or None
            )
        for field in ("eventName", "location", "sequenceEnforced"):
            if field in body:
                updated[field] = body[field]
        for field in ("registrationEnabled", "selfServiceAllowed"):
            if field in body:
                updated[field] = _required_bool(body, field)
        event_effects.validate_definition_rules(updated)
        if "activities" in body:
            _validate_notify_rule_ids(updated["activities"])
            event_payments.check_payment_lock(existing, updated["activities"])
            event_payments.check_amount_limit(
                updated["activities"], existing["activities"]
            )
    except ValidationError as exc:
        return error_response(
            "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
        )
    except event_payments.PaymentRuleError as exc:
        return _payment_rule_response(exc)

    dates_supplied = "startDate" in body or "endDate" in body
    became_single = _is_single(updated) and not _is_single(existing)
    moves: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    if _is_single(updated) and (dates_supplied or became_single):
        occurrences = _event_occurrences(tour_id, event_id, consistent_read=True)
        if became_single:
            conversion_error = _single_conversion_error(occurrences, updated)
            if conversion_error:
                return conversion_error
        moves = _occurrences_to_move(occurrences, updated)
        start_changes = updated.get("startDate") != existing.get("startDate") or any(
            before["startDate"] != after["startDate"] for before, after in moves
        )
        if start_changes and _has_participant_activity(tour_id, existing, occurrences):
            return error_response(
                "START_DATE_LOCKED",
                "The start date cannot be changed because this event already has "
                "registrations, activity or payments. You can still change the "
                "end date.",
                status_code=409,
            )
    elif dates_supplied:
        outside = [
            occurrence.get("occurrenceId")
            for occurrence in _event_occurrences(tour_id, event_id)
            if occurrence.get("status") not in CLOSED_OCCURRENCE_STATUSES
            and not _window_inside_event(occurrence, updated)
        ]
        if outside:
            return error_response(
                "OCCURRENCES_OUTSIDE_RANGE",
                "Open occurrences would fall outside the new event dates.",
                status_code=409,
                details={"occurrenceIds": outside},
            )

    updated["updatedAt"] = utc_now_iso()
    updated["updatedBy"] = get_claim(event, "sub")

    # A first payment order may lock an activity while this update is being checked;
    # writing only over the lock list that was read keeps that lock.
    locked = existing.get("paymentLockedActivityIds")
    condition = "attribute_exists(eventId) AND " + (
        "paymentLockedActivityIds = :locked"
        if locked
        else "attribute_not_exists(paymentLockedActivityIds)"
    )
    try:
        if moves:
            # The event and its occurrence change together or not at all.
            event_put = {
                "TableName": get_tour_table_name("Event", tour_id),
                "Item": updated,
                "ConditionExpression": condition,
            }
            if locked:
                event_put["ExpressionAttributeValues"] = {":locked": locked}
            occurrence_puts = []
            for before, after in moves:
                after["updatedAt"] = updated["updatedAt"]
                after["updatedBy"] = updated["updatedBy"]
                occurrence_puts.append(_moved_occurrence_op(tour_id, before, after))
            transact_write([{"Put": event_put}, *occurrence_puts])
        else:
            put_tour_item(
                "Event",
                tour_id,
                updated,
                condition_expression=condition,
                expression_values={":locked": locked} if locked else None,
            )
    except ClientError as exc:
        reasons = transaction_cancel_reasons(exc)
        if exc.response.get("Error", {}).get(
            "Code"
        ) == "ConditionalCheckFailedException" or reasons[:1] == [
            "ConditionalCheckFailed"
        ]:
            return error_response(
                "PAYMENT_LOCKED",
                "A payment was started while the event was being updated; "
                "reload and try again.",
                status_code=409,
            )
        if {"ConditionalCheckFailed", "TransactionConflict"} & set(reasons):
            return error_response(
                "EVENT_UPDATE_CONFLICT",
                "The event's occurrence changed while the event was being updated; "
                "reload and try again.",
                status_code=409,
            )
        return internal_error_response("Failed to update event")
    return success_response(updated)


def list_occurrences(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    query_params = event.get("queryStringParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    if not tour_id or not event_id:
        return bad_request_response("tourId and eventId are required in path")
    try:
        validate_tour_id(tour_id)
        validate_event_id(event_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)
    if not _get_event_definition(tour_id, event_id):
        return error_response("EVENT_NOT_FOUND", "Event not found.", status_code=404)
    items = query_tour_items(
        "EventOccurrence",
        tour_id,
        key_condition_expression="eventId = :eventId",
        expression_values={":eventId": event_id},
    )
    items = [_present_occurrence(item) for item in items]
    date_filter = query_params.get("date")
    status_filter = query_params.get("status")
    active_on = query_params.get("activeOn")
    try:
        if date_filter:
            validate_iso_date(date_filter, "date")
        if active_on:
            validate_iso_date(active_on, "activeOn")
        if status_filter:
            validate_event_occurrence_status(status_filter)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)
    if date_filter:
        items = [item for item in items if item.get("date") == date_filter]
    if active_on:
        items = [
            item
            for item in items
            if event_schedule.is_within(
                active_on, event_schedule.occurrence_window(item)
            )
        ]
    if status_filter:
        items = [item for item in items if item.get("status") == status_filter]
    return success_response(
        {
            "items": sorted(
                items,
                key=lambda item: (item.get("date", ""), item.get("dateSeq", "")),
            )
        }
    )


def get_occurrence_response(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    occurrence_id = params.get("occurrenceId")
    if not tour_id or not event_id or not occurrence_id:
        return bad_request_response(
            "tourId, eventId and occurrenceId are required in path"
        )
    try:
        validate_tour_id(tour_id)
        validate_event_id(event_id)
        validate_occurrence_id(occurrence_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)
    occurrence = _get_occurrence(tour_id, event_id, occurrence_id)
    if not occurrence:
        return error_response(
            "OCCURRENCE_NOT_FOUND", "Occurrence not found.", status_code=404
        )
    return success_response(occurrence)


def create_occurrence(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    if not tour_id or not event_id:
        return bad_request_response("tourId and eventId are required in path")
    body, err = parse_body(event)
    if err:
        return err
    event_definition = _get_event_definition(tour_id, event_id)
    if not event_definition:
        return error_response("EVENT_NOT_FOUND", "Event not found.", status_code=404)
    single = _is_single(event_definition)
    # Checked before the body, so a retried request always gets this code.
    if single and _has_live_occurrence(tour_id, event_id):
        return _single_occurrence_exists_error()
    try:
        # startDate/endDate are required; legacy ``date`` means a one-day window.
        if "startDate" not in body and body.get("date"):
            body["startDate"] = body["date"]
            body.setdefault("endDate", body["date"])
        validate_required_fields(body, ["startDate", "endDate", "seq"])
        start_date = event_schedule.optional_date(body, "startDate")
        end_date = event_schedule.optional_date(body, "endDate")
        event_schedule.validate_range(start_date, end_date)
        if body.get("date") and body["date"] != start_date:
            raise ValidationError(
                "date, when sent, must equal startDate",
                {"field": "date", "value": body["date"]},
            )
        if single and _differs_from_event_dates(start_date, end_date, event_definition):
            raise ValidationError(
                "The occurrence of a single event must have the event dates "
                f"({event_definition.get('startDate') or '...'} to "
                f"{event_definition.get('endDate') or '...'})",
                {"field": "startDate", "value": start_date},
            )
        event_schedule.validate_inside(
            start_date,
            end_date,
            event_definition.get("startDate"),
            event_definition.get("endDate"),
            "Occurrence dates",
            "event dates",
        )
        seq = int(body["seq"])
        if seq <= 0:
            raise ValidationError(
                "seq must be a positive integer", {"field": "seq", "value": body["seq"]}
            )
        occurrence_self_service = _optional_bool(body, "selfServiceAllowed")
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            return error_response(
                "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
            )
        return bad_request_response("seq must be a positive integer")

    date_seq = f"{SINGLE_KEY_PART if single else start_date}#{seq}"
    occurrence_id = f"{event_id}#{date_seq}"
    item = EventOccurrence(
        eventId=event_id,
        dateSeq=date_seq,
        occurrenceId=occurrence_id,
        date=start_date,
        seq=seq,
        startDate=start_date,
        endDate=end_date,
        selfServiceAllowed=occurrence_self_service,
        linkedOccurrenceRef=body.get("linkedOccurrenceRef"),
        restrictToAssignedUsers=True,
        updatedBy=get_claim(event, "sub"),
    ).to_dict()
    try:
        put_tour_item(
            "EventOccurrence",
            tour_id,
            item=item,
            condition_expression="attribute_not_exists(eventId) AND attribute_not_exists(dateSeq)",
        )
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        ):
            # Another request may have created the single occurrence just now.
            if single and _has_live_occurrence(tour_id, event_id):
                return _single_occurrence_exists_error()
            return error_response(
                "OCCURRENCE_ALREADY_EXISTS",
                "An occurrence for this date and sequence already exists.",
                status_code=409,
            )
        return internal_error_response("Failed to create occurrence")
    return success_response(item, status_code=201)


def update_occurrence(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    occurrence_id = params.get("occurrenceId")
    if not tour_id or not event_id or not occurrence_id:
        return bad_request_response(
            "tourId, eventId and occurrenceId are required in path"
        )
    body, err = parse_body(event)
    if err:
        return err
    occurrence = _get_occurrence(tour_id, event_id, occurrence_id)
    if not occurrence:
        return error_response(
            "OCCURRENCE_NOT_FOUND", "Occurrence not found.", status_code=404
        )
    if occurrence.get("status") in {
        EventOccurrenceStatus.COMPLETED.value,
        EventOccurrenceStatus.CANCELLED.value,
    }:
        return error_response(
            "OCCURRENCE_CLOSED", "Occurrence is already closed.", status_code=409
        )
    if "selfServiceAllowed" in body:
        try:
            self_service_value = _optional_bool(body, "selfServiceAllowed")
        except ValidationError as exc:
            return error_response(
                "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
            )
        if self_service_value is None:
            occurrence.pop("selfServiceAllowed", None)
        else:
            occurrence["selfServiceAllowed"] = self_service_value
    if "linkedOccurrenceRef" in body:
        occurrence["linkedOccurrenceRef"] = body.get("linkedOccurrenceRef")
    if "endDate" in body:
        event_definition = _get_event_definition(tour_id, event_id) or {}
        try:
            end_date = event_schedule.optional_date(body, "endDate")
            if end_date is None:
                raise ValidationError("endDate cannot be cleared", {"field": "endDate"})
            if (
                _is_single(event_definition)
                and event_definition.get("endDate")
                and end_date != event_definition["endDate"]
            ):
                raise ValidationError(
                    "The occurrence of a single event ends on the event's end date; "
                    "change the event dates instead",
                    {"field": "endDate", "value": end_date},
                )
            event_schedule.validate_range(occurrence["startDate"], end_date)
            event_schedule.validate_inside(
                occurrence["startDate"],
                end_date,
                event_definition.get("startDate"),
                event_definition.get("endDate"),
                "Occurrence dates",
                "event dates",
            )
        except ValidationError as exc:
            return error_response(
                "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
            )
        occurrence["endDate"] = end_date
    occurrence["updatedAt"] = utc_now_iso()
    occurrence["updatedBy"] = get_claim(event, "sub")
    put_tour_item(
        "EventOccurrence",
        tour_id,
        occurrence,
        condition_expression="attribute_exists(eventId)",
    )
    return success_response(occurrence)


def get_activity_overrides(event: Dict[str, Any]) -> Dict[str, Any]:
    response = get_occurrence_response(event)
    if response.get("statusCode") != 200:
        return response
    body = json.loads(response["body"])
    occurrence = body["data"]
    return success_response({"items": occurrence.get("activityOverrides", [])})


OVERRIDE_FIELDS = (
    "enabled",
    "selfServiceAllowed",
    "allowedTypeCodes",
    "note",
    "skipped",
    "opensOn",
    "closesOn",
    "disabledInputOptions",
)


def update_activity_override(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    occurrence_id = params.get("occurrenceId")
    if not tour_id or not event_id or not occurrence_id:
        return bad_request_response(
            "tourId, eventId and occurrenceId are required in path"
        )
    body, err = parse_body(event)
    if err:
        return err
    occurrence = _get_occurrence(tour_id, event_id, occurrence_id)
    event_definition = _get_event_definition(tour_id, event_id)
    if not occurrence:
        return error_response(
            "OCCURRENCE_NOT_FOUND", "Occurrence not found.", status_code=404
        )
    if not event_definition:
        return error_response("EVENT_NOT_FOUND", "Event not found.", status_code=404)
    if occurrence.get("status") in {
        EventOccurrenceStatus.COMPLETED.value,
        EventOccurrenceStatus.CANCELLED.value,
    }:
        return error_response(
            "OCCURRENCE_CLOSED", "Occurrence is already closed.", status_code=409
        )

    payment_field = event_payments.override_payment_field(body)
    if payment_field:
        return error_response(
            "PAYMENT_NOT_OVERRIDABLE",
            "Payment settings cannot be changed for one occurrence.",
            status_code=422,
            details={"field": payment_field},
        )
    activity_id = body.get("activityId")
    if not activity_id:
        return error_response(
            "VALIDATION_ERROR", "activityId is required", status_code=400
        )
    try:
        validate_activity_id(activity_id)
        validate_allowed_type_codes(body.get("allowedTypeCodes"), "allowedTypeCodes")
        if "skipped" in body and not isinstance(body.get("skipped"), bool):
            raise ValidationError("skipped must be boolean", {"field": "skipped"})
        _optional_bool(body, "selfServiceAllowed")
        if body.get("allowedTypeCodes") is not None:
            _validate_allowed_type_codes_exist(body.get("allowedTypeCodes") or [])
        opens_on = event_schedule.optional_date(body, "opensOn")
        closes_on = event_schedule.optional_date(body, "closesOn")
        event_schedule.validate_range(opens_on, closes_on, "opensOn", "closesOn")
        event_schedule.validate_inside(
            opens_on,
            closes_on,
            occurrence["startDate"],
            occurrence["endDate"],
            "Activity window",
            "occurrence dates",
        )
    except ValidationError as exc:
        return error_response(
            "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
        )

    activity_definition = _get_activity(event_definition, activity_id)
    if not activity_definition:
        return error_response(
            "ACTIVITY_NOT_FOUND", "Activity not found.", status_code=404
        )
    if "disabledInputOptions" in body:
        try:
            body["disabledInputOptions"] = (
                event_effects.validate_disabled_input_options(
                    body.get("disabledInputOptions"), activity_definition
                )
            )
        except ValidationError as exc:
            return error_response(
                "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
            )

    overrides = occurrence.get("activityOverrides", []) or []
    matched = None
    for override in overrides:
        if override.get("activityId") == activity_id:
            matched = override
            break
    if matched is None:
        matched = {"activityId": activity_id}
        overrides.append(matched)

    for field in OVERRIDE_FIELDS:
        if field in body:
            if body[field] is None:
                matched.pop(field, None)
            else:
                matched[field] = body[field]
    matched["updatedAt"] = utc_now_iso()
    matched["updatedBy"] = get_claim(event, "sub")

    if all(matched.get(field) is None for field in OVERRIDE_FIELDS if field != "note"):
        overrides = [
            override
            for override in overrides
            if override.get("activityId") != activity_id
        ]

    occurrence["activityOverrides"] = overrides
    occurrence["updatedAt"] = utc_now_iso()
    occurrence["updatedBy"] = get_claim(event, "sub")
    put_tour_item(
        "EventOccurrence",
        tour_id,
        occurrence,
        condition_expression="attribute_exists(eventId)",
    )
    return success_response({"items": overrides})


def _transition_occurrence_status(
    event: Dict[str, Any],
    expected_status: str,
    next_status: str,
    timestamp_field: str,
    cancelled: bool = False,
) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    occurrence_id = params.get("occurrenceId")
    if not tour_id or not event_id or not occurrence_id:
        return bad_request_response(
            "tourId, eventId and occurrenceId are required in path"
        )
    occurrence = _get_occurrence(tour_id, event_id, occurrence_id)
    if not occurrence:
        return error_response(
            "OCCURRENCE_NOT_FOUND", "Occurrence not found.", status_code=404
        )
    if occurrence.get("status") != expected_status:
        return error_response(
            "INVALID_OCCURRENCE_TRANSITION",
            "Invalid occurrence status transition.",
            status_code=409,
        )
    if next_status == EventOccurrenceStatus.ACTIVE.value:
        window = event_schedule.occurrence_window(occurrence)
        if not event_schedule.is_within(utc_today_iso(), window):
            return error_response(
                "OCCURRENCE_OUTSIDE_WINDOW",
                f"This occurrence can only be started between {window[0]} and "
                f"{window[1]} (UTC dates).",
                status_code=409,
            )
    now = utc_now_iso()
    occurrence["status"] = next_status
    occurrence[timestamp_field] = now
    occurrence["updatedAt"] = now
    occurrence["updatedBy"] = get_claim(event, "sub")
    if cancelled:
        body, _ = parse_body(event)
        occurrence["cancelledBy"] = get_claim(event, "sub")
        occurrence["cancelReason"] = (body or {}).get("cancelReason")
    put_tour_item(
        "EventOccurrence",
        tour_id,
        occurrence,
        condition_expression="attribute_exists(eventId)",
    )
    event_definition = _get_event_definition(tour_id, event_id) or {}
    if event_effects.is_applicant_event(event_definition):
        sync_registration_open(tour_id)
    if next_status == EventOccurrenceStatus.COMPLETED.value:
        return success_response(
            {
                **occurrence,
                "outstandingMandatoryCount": _count_outstanding_mandatory(
                    tour_id, event_id, occurrence
                ),
            }
        )
    return success_response(occurrence)


def sync_registration_open(tour_id: str) -> None:
    """Set TourMaster.registrationOpen from the tour's ACTIVE APPLICANT occurrences."""
    applicant_event_ids = {
        item.get("eventId")
        for item in scan_tour_items("Event", tour_id)
        if event_effects.is_applicant_event(item)
    }
    active = sorted(
        occurrence.get("eventId")
        for occurrence in scan_tour_items("EventOccurrence", tour_id)
        if occurrence.get("eventId") in applicant_event_ids
        and occurrence.get("status") == EventOccurrenceStatus.ACTIVE.value
    )
    table = get_table("TOUR_MASTER_TABLE")
    try:
        if active:
            table.update_item(
                Key={"tourId": tour_id},
                UpdateExpression=(
                    "SET registrationOpen = :open, registrationEventId = :eventId, "
                    "updatedAt = :now"
                ),
                ConditionExpression="attribute_exists(tourId)",
                ExpressionAttributeValues={
                    ":open": True,
                    ":eventId": active[0],
                    ":now": utc_now_iso(),
                },
            )
        else:
            table.update_item(
                Key={"tourId": tour_id},
                UpdateExpression=(
                    "SET registrationOpen = :open, updatedAt = :now "
                    "REMOVE registrationEventId"
                ),
                ConditionExpression="attribute_exists(tourId)",
                ExpressionAttributeValues={":open": False, ":now": utc_now_iso()},
            )
    except ClientError as exc:
        # The occurrence transition already succeeded; never fail it here.
        logger.error("Failed to update registrationOpen for %s: %s", tour_id, exc)


def start_occurrence(event: Dict[str, Any]) -> Dict[str, Any]:
    return _transition_occurrence_status(
        event,
        expected_status=EventOccurrenceStatus.PLANNED.value,
        next_status=EventOccurrenceStatus.ACTIVE.value,
        timestamp_field="startedAt",
    )


def complete_occurrence(event: Dict[str, Any]) -> Dict[str, Any]:
    return _transition_occurrence_status(
        event,
        expected_status=EventOccurrenceStatus.ACTIVE.value,
        next_status=EventOccurrenceStatus.COMPLETED.value,
        timestamp_field="completedAt",
    )


def cancel_occurrence(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    occurrence = _get_occurrence(
        params.get("tourId"), params.get("eventId"), params.get("occurrenceId")
    )
    if not occurrence:
        return error_response(
            "OCCURRENCE_NOT_FOUND", "Occurrence not found.", status_code=404
        )
    if occurrence.get("status") in {
        EventOccurrenceStatus.COMPLETED.value,
        EventOccurrenceStatus.CANCELLED.value,
    }:
        return error_response(
            "INVALID_OCCURRENCE_TRANSITION",
            "Invalid occurrence status transition.",
            status_code=409,
        )
    return _transition_occurrence_status(
        event,
        expected_status=occurrence.get("status"),
        next_status=EventOccurrenceStatus.CANCELLED.value,
        timestamp_field="cancelledAt",
        cancelled=True,
    )


def _applicant_participants(tour_id: str) -> List[Dict[str, Any]]:
    """Applicants shaped like rider rows (``riderId`` holds the pre-registration ID)."""
    participants = []
    for applicant in applicant_service.all_applicants(tour_id):
        participants.append(
            {
                "riderId": applicant.get("preRegistrationId"),
                "participantId": applicant.get("preRegistrationId"),
                "profileId": applicant.get("profileId"),
                "status": applicant.get("status"),
                "allocatedRiderId": applicant.get("riderId"),
                "updatedAt": applicant.get("updatedAt"),
                "createdAt": applicant.get("createdAt"),
            }
        )
    return participants


def _activity_participant_ids(
    event_definition: Dict[str, Any],
    activity: Dict[str, Any],
    participants: List[Dict[str, Any]],
) -> set:
    """Participants expected to record the activity (status-eligible for APPLICANT)."""
    if not event_effects.is_applicant_event(event_definition):
        return {item.get("riderId") for item in participants if item.get("riderId")}
    eligible = applicant_service.eligible_statuses(activity)
    return {
        item.get("riderId")
        for item in participants
        if item.get("riderId") and item.get("status") in eligible
    }


def _count_outstanding_mandatory(
    tour_id: str, event_id: str, occurrence: Dict[str, Any]
) -> int:
    event_definition = _get_event_definition(tour_id, event_id) or {}
    mandatory_activities = [
        activity
        for activity in event_definition.get("activities", [])
        if activity.get("mandatory")
        and _effective_activity_enabled(occurrence, activity)
    ]
    if not mandatory_activities:
        return 0
    if event_effects.is_applicant_event(event_definition):
        riders = _applicant_participants(tour_id)
    else:
        riders = scan_tour_items("TourRider", tour_id)
    records = occurrence_records(tour_id, occurrence["occurrenceId"])
    completed_pairs = {
        (record.get("riderId"), record.get("activityId")) for record in records
    }
    outstanding = 0
    for activity in mandatory_activities:
        for rider_id in _activity_participant_ids(event_definition, activity, riders):
            if (rider_id, activity.get("activityId")) not in completed_pairs:
                outstanding += 1
    return outstanding


def _completion_activity_ids(
    event_definition: Dict[str, Any], occurrence: Dict[str, Any]
) -> List[str]:
    required: List[str] = []
    for activity in event_definition.get("activities", []) or []:
        activity_id = activity.get("activityId")
        if not activity_id:
            continue
        if not _effective_activity_enabled(occurrence, activity):
            continue
        if _is_activity_skipped_by_organizer(occurrence, activity_id):
            continue
        required.append(activity_id)
    return required


def _rider_event_completion_reached(
    rider_id: str,
    event_definition: Dict[str, Any],
    occurrence: Dict[str, Any],
    records: List[Dict[str, Any]],
) -> bool:
    required_ids = _completion_activity_ids(event_definition, occurrence)
    if not required_ids:
        return False
    rider_completed = {
        record.get("activityId")
        for record in records
        if record.get("riderId") == rider_id
        and record.get("outcome")
        in {EventRecordOutcome.COMPLETED.value, EventRecordOutcome.OPTED_OUT.value}
    }
    return all(activity_id in rider_completed for activity_id in required_ids)


def create_activity_record(event: Dict[str, Any]) -> Dict[str, Any]:
    """Staff activity record (``POST .../records``)."""
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    occurrence_id = params.get("occurrenceId")
    if not tour_id or not event_id or not occurrence_id:
        return bad_request_response(
            "tourId, eventId and occurrenceId are required in path"
        )
    body, err = parse_body(event)
    if err:
        return err
    if not isinstance(body, dict):
        return bad_request_response("Request body must be a JSON object")
    # ``participantId`` is the scope-neutral name; ``riderId`` stays accepted.
    participant_id = body.get("participantId") or body.get("riderId")
    applicant_scope = event_scope(tour_id, event_id) == ParticipantScope.APPLICANT.value
    try:
        validate_required_fields(body, ["activityId", "method", "timestamp"])
        validate_activity_id(body["activityId"])
        if participant_id:
            validate_rider_id(participant_id, "participantId")
        elif not applicant_scope:
            raise ValidationError(
                "Missing required fields: riderId", {"field": "riderId"}
            )
        validate_iso_datetime(body["timestamp"], "timestamp")
        if body["method"] == SELF_SERVICE_METHOD:
            raise ValidationError(
                "method SELF_SERVICE is reserved for rider self-service records",
                {"field": "method", "value": body["method"]},
            )
    except ValidationError as exc:
        return error_response(
            "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
        )

    return record_activity(
        event,
        tour_id=tour_id,
        event_id=event_id,
        occurrence_id=occurrence_id,
        body=body,
        rider_id=participant_id,
        recorded_by=get_claim(event, "sub", "system"),
        self_service=False,
    )


def event_scope(tour_id: Optional[str], event_id: Optional[str]) -> str:
    """Participant scope of an event (TOUR_RIDER when unknown or missing)."""
    if not tour_id or not event_id:
        return ParticipantScope.TOUR_RIDER.value
    try:
        validate_tour_id(tour_id)
        validate_event_id(event_id)
        definition = _get_event_definition(tour_id, event_id)
    except (ValidationError, ClientError):
        return ParticipantScope.TOUR_RIDER.value
    return event_effects.scope_of(definition or {})


def event_scope_for_path(event: Dict[str, Any]) -> str:
    params = event.get("pathParameters") or {}
    return event_scope(params.get("tourId"), params.get("eventId"))


def _activity_window_error(
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
    body: Dict[str, Any],
    self_service: bool,
) -> Optional[Dict[str, Any]]:
    """Records must fall inside the activity window.

    Rider self-service is checked against the server's UTC date. Staff records
    are checked against the record ``timestamp`` so scans captured offline still
    sync after midnight.
    """
    day = utc_today_iso() if self_service else str(body.get("timestamp") or "")[:10]
    window = event_schedule.activity_window(occurrence, activity)
    if event_schedule.is_within(day, window):
        return None
    return error_response(
        "ACTIVITY_WINDOW_CLOSED",
        f"This activity is open from {window[0]} to {window[1]} (UTC dates).",
        status_code=409,
        details={"opensOn": window[0], "closesOn": window[1]},
    )


def variant_error(
    activity: Dict[str, Any],
    body: Dict[str, Any],
    outcome: str,
    self_service: bool,
) -> Optional[Dict[str, Any]]:
    variant_options = activity.get("variantOptions") or []
    variant_selected = body.get("variantSelected")
    variant_required = not self_service or outcome == EventRecordOutcome.COMPLETED.value
    if (
        variant_options
        and (variant_required or variant_selected is not None)
        and variant_selected not in variant_options
    ):
        return error_response(
            "VALIDATION_ERROR",
            "variantSelected is required and must match variantOptions.",
            status_code=400,
        )
    return None


def record_rules_error(
    event_definition: Dict[str, Any],
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
    records: List[Dict[str, Any]],
    participant_id: str,
) -> Optional[Dict[str, Any]]:
    """Duplicate, sequence and prerequisite rules shared by both participant scopes."""
    activity_id = activity.get("activityId")
    # One payment per participant, so a payment activity is never repeatable.
    if (
        event_payments.requires_payment(activity)
        or event_effects.effect_of(activity) not in event_effects.REPEATABLE_EFFECTS
    ):
        for record in records:
            if (
                record.get("riderId") == participant_id
                and record.get("activityId") == activity_id
            ):
                return error_response(
                    "DUPLICATE_ACTIVITY_RECORD",
                    "Activity already recorded for this rider.",
                    status_code=409,
                )

    sequence_enforced = bool(event_definition.get("sequenceEnforced"))
    completed_activity_ids = {
        record.get("activityId")
        for record in records
        if record.get("riderId") == participant_id
        and record.get("outcome")
        in {EventRecordOutcome.COMPLETED.value, EventRecordOutcome.OPTED_OUT.value}
    }
    prerequisites = set(activity.get("prerequisiteActivityIds") or [])
    if sequence_enforced:
        current_sequence = activity.get("sequenceNo")
        for candidate in event_definition.get("activities") or []:
            candidate_sequence = candidate.get("sequenceNo")
            candidate_id = candidate.get("activityId")
            if (
                candidate_id == activity_id
                or candidate_sequence is None
                or current_sequence is None
            ):
                continue
            if candidate_sequence >= current_sequence:
                continue
            if not _effective_activity_enabled(occurrence, candidate):
                continue
            prerequisites.add(candidate_id)
    if sequence_enforced or prerequisites:
        missing = [
            prerequisite_id
            for prerequisite_id in prerequisites
            if prerequisite_id not in completed_activity_ids
        ]
        if missing:
            return error_response(
                "PREREQUISITE_NOT_MET",
                "Prerequisite activity not yet completed.",
                status_code=409,
            )
    return None


def _load_record_target(
    tour_id: str, event_id: str, occurrence_id: str, activity_id: str
) -> Tuple[
    Optional[Dict[str, Any]],
    Optional[Dict[str, Any]],
    Optional[Dict[str, Any]],
    Optional[Dict[str, Any]],
]:
    """Return ``(eventDefinition, occurrence, activity, error)`` of a record."""
    event_definition = _get_event_definition(tour_id, event_id)
    occurrence = _get_occurrence(tour_id, event_id, occurrence_id)
    if not event_definition:
        error = error_response("EVENT_NOT_FOUND", "Event not found.", status_code=404)
        return None, None, None, error
    if not occurrence:
        error = error_response(
            "OCCURRENCE_NOT_FOUND", "Occurrence not found.", status_code=404
        )
        return None, None, None, error
    activity = _get_activity(event_definition, activity_id)
    if not activity:
        return None, None, None, _activity_not_found()
    return event_definition, occurrence, activity, None


def _activity_not_found() -> Dict[str, Any]:
    return error_response("ACTIVITY_NOT_FOUND", "Activity not found.", status_code=404)


def _occurrence_open_error(
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
    body: Dict[str, Any],
    self_service: bool,
) -> Optional[Dict[str, Any]]:
    if occurrence.get("status") != EventOccurrenceStatus.ACTIVE.value:
        return error_response(
            "OCCURRENCE_NOT_ACTIVE", "Occurrence is not active.", status_code=409
        )
    return _activity_window_error(occurrence, activity, body, self_service)


def _self_service_error(
    event_definition: Dict[str, Any],
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    if is_staff_only_effect(activity):
        return error_response(
            "STAFF_ONLY_ACTIVITY",
            "Only organizers can record this activity.",
            status_code=403,
        )
    if not _activity_self_service(event_definition, occurrence, activity):
        return error_response(
            "SELF_SERVICE_NOT_ALLOWED",
            "Self-service is not allowed for this activity.",
            status_code=403,
        )
    return None


def _unavailable_activity_error(
    occurrence: Dict[str, Any], activity: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Riders do not see disabled or organiser-skipped activities."""
    if not _effective_activity_enabled(
        occurrence, activity
    ) or _is_activity_skipped_by_organizer(occurrence, activity.get("activityId")):
        return _activity_not_found()
    return None


def _registered_rider(
    tour_id: str,
    event_definition: Dict[str, Any],
    occurrence_id: str,
    rider_id: Optional[str],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Return ``(tourRider, error)`` including the event registration rule."""
    rider = get_tour_item("TourRider", tour_id, {"riderId": rider_id})
    if not rider:
        return None, error_response(
            "RIDER_NOT_FOUND", "Rider not found.", status_code=404
        )
    if event_definition.get(
        "registrationEnabled"
    ) is True and not event_registration.get_registration(
        tour_id, occurrence_id, rider_id
    ):
        return None, error_response(
            "RIDER_NOT_REGISTERED_FOR_EVENT",
            "The rider is not registered for this event occurrence.",
            status_code=403,
        )
    return rider, None


def _payment_record_error(
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
    body: Dict[str, Any],
    self_service: bool,
) -> Optional[Dict[str, Any]]:
    """A payment activity is completed only by paying; riders may still opt out."""
    if not event_payments.requires_payment(activity):
        return None
    if not self_service:
        return error_response(
            "USE_OFFLINE_PAYMENT",
            "This activity needs a payment; record an offline payment instead.",
            status_code=409,
        )
    if body.get("outcome") == EventRecordOutcome.OPTED_OUT.value:
        return None
    return _unavailable_activity_error(occurrence, activity) or error_response(
        "PAYMENT_REQUIRED",
        "This activity is completed by paying for it.",
        status_code=409,
    )


def record_activity(
    event: Dict[str, Any],
    tour_id: str,
    event_id: str,
    occurrence_id: str,
    body: Dict[str, Any],
    rider_id: Optional[str],
    recorded_by: str,
    self_service: bool,
    caller_profile_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Shared activity record logic used by staff records and rider self-records.

    APPLICANT-scope events continue in ``applicant_events`` (participants are
    applicants keyed by pre-registration ID); ``rider_id`` then holds the staff
    supplied participant ID (or None for rider self-service, where the caller's
    ``caller_profile_id`` identifies the applicant).

    ``self_service=True`` (rider self-record) differs from staff recording only in:
    the calculated self-service permission is checked instead of staff assignment
    (``restrictToAssignedUsers``) access, ``typeCode`` is not required and the
    allowed-ID-type check is skipped, disabled or organiser-skipped activities are
    not available, and ``variantSelected`` is only required for ``COMPLETED``.
    """
    event_definition, occurrence, activity, error = _load_record_target(
        tour_id, event_id, occurrence_id, body["activityId"]
    )
    if error:
        return error
    if body.get("outcome") == EventRecordOutcome.PAYMENT_PENDING.value:
        return error_response(
            "VALIDATION_ERROR",
            "outcome must be COMPLETED or OPTED_OUT",
            status_code=400,
        )
    if not self_service and not _effective_activity_enabled(occurrence, activity):
        return _activity_not_found()

    # Staff get USE_OFFLINE_PAYMENT whatever the occurrence state: offline payments
    # are also taken after the window has closed.
    if not self_service:
        error = _payment_record_error(occurrence, activity, body, self_service)
        if error:
            return error
    error = _occurrence_open_error(occurrence, activity, body, self_service)
    if error:
        return error
    if self_service:
        error = _self_service_error(
            event_definition, occurrence, activity
        ) or _payment_record_error(occurrence, activity, body, self_service)
        if error:
            return error

    if event_effects.is_applicant_event(event_definition):
        if self_service:
            error = _unavailable_activity_error(occurrence, activity)
            if error:
                return error
        import applicant_events  # pylint: disable=import-outside-toplevel

        return applicant_events.record_applicant_activity(
            event,
            tour_id=tour_id,
            event_definition=event_definition,
            occurrence=occurrence,
            activity=activity,
            body=body,
            participant_id=rider_id,
            recorded_by=recorded_by,
            self_service=self_service,
            caller_profile_id=caller_profile_id,
        )

    try:
        inputs = event_effects.validate_inputs(
            activity,
            _find_override(occurrence, activity.get("activityId")),
            body.get("inputs"),
        )
    except event_effects.InputError as exc:
        return error_response(
            exc.code, exc.message, status_code=422, details=exc.details
        )

    rider, error = _registered_rider(tour_id, event_definition, occurrence_id, rider_id)
    if error:
        return error

    if not self_service:
        access_denied = _check_event_scan_access(
            event, tour_id, event_definition, occurrence, activity, rider_id
        )
        if access_denied:
            return access_denied

    if self_service:
        error = _unavailable_activity_error(occurrence, activity)
        if error:
            return error

    flagged = False
    flag_reason = None
    if rider.get(
        "baggageStatus"
    ) == BaggageStatus.WITH_RIDER.value and _is_baggage_event(event_definition):
        baggage_released_at = rider.get("baggageReleasedAt")
        if baggage_released_at and body["timestamp"] < baggage_released_at:
            flagged = True
            flag_reason = "LATE_SYNC_BEFORE_BAGGAGE_RELEASE"
        else:
            rider_profile = (
                get_item("RIDER_PROFILE_TABLE", {"profileId": rider.get("profileId")})
                or {}
            )
            rider_name = rider_profile.get("name", rider_id)
            release_date = baggage_released_at or "an earlier date"
            return error_response(
                "BAGGAGE_NOT_IN_TOUR",
                f"{rider_name}'s baggage was returned to them on {release_date} and can no longer be scanned.",
                status_code=409,
            )

    outcome = body.get("outcome", EventRecordOutcome.COMPLETED.value)
    if outcome == EventRecordOutcome.OPTED_OUT.value and not activity.get(
        "allowOptOut", False
    ):
        return error_response(
            "VALIDATION_ERROR", "This activity does not allow opt-out.", status_code=400
        )

    type_code = None
    if not self_service:
        type_code = body.get("typeCode")
        requires_type_code = outcome != EventRecordOutcome.OPTED_OUT.value
        effective_allowed_type_codes = _effective_allowed_type_codes(
            event_definition, occurrence, activity
        )
        if requires_type_code and not type_code:
            return error_response(
                "VALIDATION_ERROR",
                "typeCode is required for this activity record.",
                status_code=400,
            )
        if type_code and type_code not in effective_allowed_type_codes:
            return error_response(
                "SCAN_TYPE_NOT_ALLOWED",
                "The scanned type is not allowed for this event activity.",
                status_code=400,
            )

    variant_err = variant_error(activity, body, outcome, self_service)
    if variant_err:
        return variant_err
    variant_selected = body.get("variantSelected")

    records = occurrence_records(tour_id, occurrence_id)
    rule_error = record_rules_error(
        event_definition, occurrence, activity, records, rider_id
    )
    if rule_error:
        return rule_error

    record_id = f"{rider_id}#{body['activityId']}#{body['timestamp']}"
    bag_label = None
    hotel_id = None
    if not self_service:
        type_map = _get_enabled_id_code_types()
        bag_label = ((type_map.get(type_code) or {}).get("config", {}) or {}).get(
            "name"
        )
        hotel_id = (_load_user_assignment(tour_id, recorded_by) or {}).get("hotelId")

    item = EventActivityRecord(
        occurrenceId=occurrence_id,
        recordId=record_id,
        eventId=event_id,
        activityId=body["activityId"],
        activityName=activity.get("name"),
        riderId=rider_id,
        scannedBy=recorded_by,
        typeCode=type_code,
        bagLabel=bag_label,
        outcome=EventRecordOutcome(outcome),
        variantSelected=variant_selected,
        hotelId=hotel_id,
        method=SELF_SERVICE_METHOD if self_service else body["method"],
        timestamp=body["timestamp"],
        syncedAt=utc_now_iso(),
        isFlagged=flagged,
        flagReason=flag_reason,
        participantType=ParticipantScope.TOUR_RIDER.value,
        inputs=inputs or None,
    ).to_dict()

    try:
        put_tour_item(
            "EventActivityLogs",
            tour_id,
            item=item,
            condition_expression="attribute_not_exists(occurrenceId) AND attribute_not_exists(recordId)",
        )
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        ):
            return error_response(
                "DUPLICATE_ACTIVITY_RECORD",
                "Activity already recorded for this rider.",
                status_code=409,
            )
        return internal_error_response("Failed to create activity record")

    _notify_tour_rider_record(
        tour_id,
        event_definition,
        occurrence,
        activity,
        rider,
        records,
        item,
        recorded_by,
    )
    return success_response(item, status_code=201)


def _notify_tour_rider_record(
    tour_id: str,
    event_definition: Dict[str, Any],
    occurrence: Dict[str, Any],
    activity: Dict[str, Any],
    rider: Dict[str, Any],
    records: List[Dict[str, Any]],
    item: Dict[str, Any],
    actor: str,
) -> None:
    """Notifications of a new tour rider record. ``records`` excludes ``item``."""
    rider_id = item["riderId"]
    event_id = item["eventId"]
    notification_config = event_definition.get("notificationConfig") or {}
    completion_before = _rider_event_completion_reached(
        rider_id, event_definition, occurrence, records
    )
    completion_after = _rider_event_completion_reached(
        rider_id, event_definition, occurrence, records + [item]
    )
    if (
        notification_config.get("completionNotifyEnabled")
        and not completion_before
        and completion_after
    ):
        # notify() never raises, so a notification problem cannot fail the activity record.
        notify(
            rule_id=notification_config.get("completionRuleId")
            or "EVENT_COMPLETED_BY_RIDER",
            tour_id=tour_id,
            context={
                "tourId": tour_id,
                "eventId": event_id,
                "eventName": event_definition.get("eventName"),
                "occurrenceId": item["occurrenceId"],
                "riderId": rider_id,
                "activityId": item["activityId"],
                "timestamp": item["timestamp"],
            },
            audience_override=[f"TOUR#{tour_id}#RIDER#{rider_id}"],
            actor=actor,
        )
    if activity.get("notifyOnRecordRuleId"):
        notify(
            rule_id=activity["notifyOnRecordRuleId"],
            tour_id=tour_id,
            context={
                "tourId": tour_id,
                "eventId": event_id,
                "eventName": event_definition.get("eventName"),
                "activityId": item["activityId"],
                "activityName": activity.get("name"),
                "riderId": rider_id,
                "profileId": rider.get("profileId"),
            },
            audience_override=[f"TOUR#{tour_id}#RIDER#{rider_id}"],
            actor=actor,
        )


# ---------------------------------------------------------------------------
# Payments: eligibility check and completion (called by the payments layer)
# ---------------------------------------------------------------------------


@dataclass
class RecordContext:
    """The activity and participant a payment completes."""

    event_definition: Dict[str, Any]
    occurrence: Dict[str, Any]
    activity: Dict[str, Any]
    participant_id: str
    participant_type: str
    rider: Optional[Dict[str, Any]] = None
    applicant: Optional[Dict[str, Any]] = None


@dataclass
class PaymentCompletion:
    """The writes that complete a paid activity, for the caller's transaction.

    ``items`` are ``transact_write`` operations; call ``after_commit`` once they
    are written. When a record already exists, ``items`` is empty and
    ``existing_record`` holds it. ``status_not_applied`` means the configured
    ``onSuccessStatus`` could not be set.
    """

    items: List[Dict[str, Any]]
    after_commit: Callable[[], None]
    record: Optional[Dict[str, Any]] = None
    existing_record: Optional[Dict[str, Any]] = None
    status_not_applied: bool = False


def check_self_record_eligibility(
    tour_id: str,
    event_id: str,
    occurrence_id: str,
    activity_id: str,
    identity: Dict[str, Any],
) -> Tuple[Optional[RecordContext], Optional[Dict[str, Any]]]:
    """Run the rider self-record checks of an activity without writing anything.

    ``identity`` comes from the caller's login, never from the request:
    ``profileId`` and, for tour rider events, ``riderId``. Returns
    ``(context, None)`` or ``(None, error_response)``. It applies to existing
    participants, so not to pre-registration.
    """
    event_definition, occurrence, activity, error = _load_record_target(
        tour_id, event_id, occurrence_id, activity_id
    )
    if error:
        return None, error
    error = _occurrence_open_error(
        occurrence, activity, {}, True
    ) or _self_service_error(event_definition, occurrence, activity)
    if error:
        return None, error

    context = RecordContext(
        event_definition=event_definition,
        occurrence=occurrence,
        activity=activity,
        participant_id="",
        participant_type=event_effects.scope_of(event_definition),
    )
    if event_effects.is_applicant_event(event_definition):
        import applicant_events  # pylint: disable=import-outside-toplevel

        error = _unavailable_activity_error(occurrence, activity)
        if error:
            return None, error
        context.applicant, error = applicant_events.check_self_record_applicant(
            tour_id, activity, identity.get("profileId")
        )
        if error:
            return None, error
        context.participant_id = context.applicant["preRegistrationId"]
    else:
        if not identity.get("riderId"):
            return None, rider_not_in_tour_response()
        context.rider, error = _registered_rider(
            tour_id, event_definition, occurrence_id, identity["riderId"]
        )
        if error:
            return None, error
        if not event_registration.is_active_rider(context.rider):
            return None, rider_not_in_tour_response()
        error = _unavailable_activity_error(occurrence, activity)
        if error:
            return None, error
        context.participant_id = identity["riderId"]

    error = record_rules_error(
        event_definition,
        occurrence,
        activity,
        occurrence_records(tour_id, occurrence_id),
        context.participant_id,
    )
    if error:
        return None, error
    return context, None


def self_record_candidates(
    tour_id: str, event_definition: Dict[str, Any], activity: Dict[str, Any]
) -> List[Tuple[str, str, str]]:
    """``(occurrenceId, participantId, profileId)`` of everyone who could record the
    activity themselves today.

    The rules of ``check_self_record_eligibility``, applied to all participants of
    the event with each table read once. Used for payment due reminders.
    """
    occurrences = [
        occurrence
        for occurrence in _event_occurrences(tour_id, event_definition["eventId"])
        if not (
            _occurrence_open_error(occurrence, activity, {}, True)
            or _self_service_error(event_definition, occurrence, activity)
            or _unavailable_activity_error(occurrence, activity)
        )
    ]
    if not occurrences:
        return []

    applicant_event = event_effects.is_applicant_event(event_definition)
    if applicant_event:
        import applicant_events  # pylint: disable=import-outside-toplevel

        participants = {
            item["preRegistrationId"]: item.get("profileId")
            for item in applicant_events.self_record_applicants(tour_id, activity)
        }
    else:
        participants = {
            item["riderId"]: item.get("profileId")
            for item in scan_tour_items("TourRider", tour_id)
            if event_registration.is_active_rider(item)
        }

    found = []
    for occurrence in occurrences:
        occurrence_id = occurrence["occurrenceId"]
        eligible = participants
        if not applicant_event and event_definition.get("registrationEnabled") is True:
            registered = {
                item.get("riderId")
                for item in event_registration.list_registrations(
                    tour_id, occurrence_id
                )
            }
            eligible = {k: v for k, v in participants.items() if k in registered}
        records = occurrence_records(tour_id, occurrence_id)
        found.extend(
            (occurrence_id, participant_id, profile_id)
            for participant_id, profile_id in eligible.items()
            if profile_id
            and not record_rules_error(
                event_definition, occurrence, activity, records, participant_id
            )
        )
    return found


def check_staff_payment_eligibility(
    tour_id: str,
    event_id: str,
    occurrence_id: str,
    activity_id: str,
    participant_type: str,
    participant_id: str,
) -> Tuple[Optional[RecordContext], Optional[Dict[str, Any]]]:
    """Run the staff record checks of a payment taken offline, writing nothing.

    Unlike ``check_self_record_eligibility`` the self-service gate and the activity
    window do not apply: staff also record payments after the window has closed.
    Returns ``(context, None)`` or ``(None, error_response)``.
    """
    event_definition, occurrence, activity, error = _load_record_target(
        tour_id, event_id, occurrence_id, activity_id
    )
    if error:
        return None, error
    if not _effective_activity_enabled(occurrence, activity):
        return None, _activity_not_found()
    if occurrence.get("status") != EventOccurrenceStatus.ACTIVE.value:
        return None, error_response(
            "OCCURRENCE_NOT_ACTIVE", "Occurrence is not active.", status_code=409
        )
    scope = event_effects.scope_of(event_definition)
    if participant_type != scope:
        return None, error_response(
            "VALIDATION_ERROR",
            f"participantType must be {scope} for this event.",
            status_code=400,
        )

    context = RecordContext(
        event_definition=event_definition,
        occurrence=occurrence,
        activity=activity,
        participant_id=participant_id,
        participant_type=scope,
    )
    if event_effects.is_applicant_event(event_definition):
        import applicant_events  # pylint: disable=import-outside-toplevel

        context.applicant, error = applicant_events.check_staff_record_applicant(
            tour_id, activity, participant_id
        )
    else:
        context.rider, error = _registered_rider(
            tour_id, event_definition, occurrence_id, participant_id
        )
    error = error or record_rules_error(
        event_definition,
        occurrence,
        activity,
        occurrence_records(tour_id, occurrence_id),
        participant_id,
    )
    if error:
        return None, error
    return context, None


def load_payment_record_context(
    tour_id: str, order: Dict[str, Any]
) -> Tuple[Optional[RecordContext], Optional[Dict[str, Any]]]:
    """The context of a paid activity order, without eligibility checks.

    The money has been taken, so the occurrence state, window and participant
    status no longer prevent the record.
    """
    event_definition, occurrence, activity, error = _load_record_target(
        tour_id, order["eventId"], order["occurrenceId"], order["activityId"]
    )
    if error:
        return None, error
    participant_id = order["participantId"]
    context = RecordContext(
        event_definition=event_definition,
        occurrence=occurrence,
        activity=activity,
        participant_id=participant_id,
        participant_type=event_effects.scope_of(event_definition),
    )
    if event_effects.is_applicant_event(event_definition):
        context.applicant = applicant_service.get_applicant(tour_id, participant_id)
    else:
        context.rider = get_tour_item("TourRider", tour_id, {"riderId": participant_id})
    return context, None


def _payment_record(
    context: RecordContext,
    order_id: str,
    method: str,
    recorded_by: str,
    outcome: EventRecordOutcome,
    pending: Optional[Dict[str, Any]] = None,
    late: bool = False,
) -> Dict[str, Any]:
    """The activity record of a payment; ``pending`` is the entry it replaces."""
    activity_id = context.activity["activityId"]
    now = utc_now_iso()
    return EventActivityRecord(
        occurrenceId=context.occurrence["occurrenceId"],
        recordId=(
            pending["recordId"]
            if pending
            else f"{context.participant_id}#{activity_id}#{now}"
        ),
        eventId=context.event_definition["eventId"],
        activityId=activity_id,
        activityName=context.activity.get("name"),
        riderId=context.participant_id,
        scannedBy=recorded_by,
        timestamp=now,
        method=method,
        outcome=outcome,
        syncedAt=now,
        participantType=context.participant_type,
        paymentOrderId=order_id,
        lateCompletion=True if late else None,
        createdAt=(pending or {}).get("createdAt") or now,
    ).to_dict()


def build_payment_pending_item(
    tour_id: str,
    context: RecordContext,
    order_id: str,
    method: str,
    recorded_by: str,
) -> Dict[str, Any]:
    """Transaction item of the activity entry written with a new payment order.

    It traces the order to the participant before any money moves. It does not
    count as done until the payment succeeds.
    """
    record = _payment_record(
        context,
        order_id,
        method,
        recorded_by,
        EventRecordOutcome.PAYMENT_PENDING,
    )
    return applicant_service.record_put_op(tour_id, record)


def _superseded_pending_item(
    tour_id: str, pending: Dict[str, Any], cancelled_by: str
) -> Dict[str, Any]:
    """Close the entry of a payment whose activity was recorded some other way."""
    record = {
        **pending,
        "cancelledAt": utc_now_iso(),
        "cancelledBy": cancelled_by,
        "cancelReason": "Paid after the activity was already recorded",
    }
    return applicant_service.record_put_op(tour_id, record, replaces_pending=True)


def build_payment_completion_items(
    tour_id: str,
    context: RecordContext,
    order: Dict[str, Any],
    method: str,
    recorded_by: str,
    late: bool,
) -> PaymentCompletion:
    """Build the record (and applicant status change) of a successful payment.

    ``method`` is ``PAYMENT`` (online) or ``MANUAL`` (offline). Nothing is
    written here. The activity window and occurrence state are not checked;
    ``late`` marks a payment that arrived after the window.
    """
    if method not in {PAYMENT_METHOD, "MANUAL"}:
        raise ValueError(f"Unsupported payment record method: {method}")
    activity_id = context.activity["activityId"]
    occurrence_id = context.occurrence["occurrenceId"]
    all_records = _scan_records_for_occurrence(tour_id, occurrence_id)
    records = _counted_records(all_records)
    pending = next(
        (
            item
            for item in _pending_payment_records(all_records)
            if item.get("paymentOrderId") == order["orderId"]
        ),
        None,
    )
    for existing in records:
        if (
            existing.get("riderId") == context.participant_id
            and existing.get("activityId") == activity_id
        ):
            return PaymentCompletion(
                items=(
                    [_superseded_pending_item(tour_id, pending, recorded_by)]
                    if pending
                    else []
                ),
                after_commit=lambda: None,
                existing_record=existing,
            )

    record = _payment_record(
        context,
        order["orderId"],
        method,
        recorded_by,
        EventRecordOutcome.COMPLETED,
        pending=pending,
        late=late,
    )

    if context.participant_type == ParticipantScope.APPLICANT.value:
        import applicant_events  # pylint: disable=import-outside-toplevel

        items, after_commit, status_not_applied = applicant_events.payment_completion(
            tour_id,
            context.event_definition,
            context.activity,
            context.applicant,
            record,
            replaces_pending=pending is not None,
        )
        return PaymentCompletion(
            items=items,
            after_commit=after_commit,
            record=record,
            status_not_applied=status_not_applied,
        )

    def notify_rider() -> None:
        _notify_tour_rider_record(
            tour_id,
            context.event_definition,
            context.occurrence,
            context.activity,
            context.rider or {},
            records,
            record,
            recorded_by,
        )

    return PaymentCompletion(
        items=[
            applicant_service.record_put_op(
                tour_id, record, replaces_pending=pending is not None
            )
        ],
        after_commit=notify_rider,
        record=record,
    )


def cancel_record(
    tour_id: str,
    record: Dict[str, Any],
    cancelled_by: str,
    cancel_reason: Optional[str],
) -> Dict[str, Any]:
    """Shared activity record cancel used by staff and rider self-service cancels."""
    if record.get("cancelledAt"):
        return error_response(
            "RECORD_ALREADY_CANCELLED", "Record is already cancelled.", status_code=409
        )
    record["cancelledAt"] = utc_now_iso()
    record["cancelledBy"] = cancelled_by
    record["cancelReason"] = cancel_reason
    put_tour_item(
        "EventActivityLogs",
        tour_id,
        record,
        condition_expression="attribute_exists(occurrenceId)",
    )
    if record.get("participantType") == ParticipantScope.APPLICANT.value and record.get(
        "inputs"
    ):
        applicant_service.clear_cancelled_inputs(tour_id, record)
    return success_response(record)


def effect_record_cancel_error(
    tour_id: str, event_id: str, record: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Records made by a payment, or that changed the participant, cannot be cancelled."""
    if record.get("paymentOrderId"):
        return error_response(
            "PAYMENT_RECORD_NOT_CANCELLABLE",
            "This record was created by a payment and cannot be cancelled.",
            status_code=409,
        )
    event_definition = _get_event_definition(tour_id, event_id) or {}
    activity = _get_activity(event_definition, record.get("activityId")) or {}
    if (
        event_effects.effect_of(activity) in event_effects.NON_CANCELLABLE_EFFECTS
        or record.get("statusAfter")
        or record.get("allocatedRiderId")
    ):
        return error_response(
            "EFFECT_RECORD_NOT_CANCELLABLE",
            "This record changed the participant's status and cannot be cancelled; "
            "record a new decision instead.",
            status_code=409,
        )
    return None


def cancel_activity_record(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    occurrence_id = params.get("occurrenceId")
    record_id = params.get("recordId")
    if not tour_id or not event_id or not occurrence_id or not record_id:
        return bad_request_response(
            "tourId, eventId, occurrenceId and recordId are required in path"
        )
    record = get_tour_item(
        "EventActivityLogs",
        tour_id,
        {"occurrenceId": occurrence_id, "recordId": record_id},
    )
    if not record:
        return error_response("RECORD_NOT_FOUND", "Record not found.", status_code=404)
    if record.get("cancelledAt"):
        return error_response(
            "RECORD_ALREADY_CANCELLED", "Record is already cancelled.", status_code=409
        )
    effect_error = effect_record_cancel_error(tour_id, event_id, record)
    if effect_error:
        return effect_error
    body, err = parse_body(event)
    if err:
        return err
    return cancel_record(
        tour_id, record, get_claim(event, "sub"), (body or {}).get("cancelReason")
    )


def _load_event_dashboard_context(
    event: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Validate the path and load the data shared by the dashboard and progress endpoints."""
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    occurrence_id = params.get("occurrenceId")
    if not tour_id or not event_id or not occurrence_id:
        return None, bad_request_response(
            "tourId, eventId and occurrenceId are required in path"
        )
    try:
        validate_tour_id(tour_id)
        validate_event_id(event_id)
        validate_occurrence_id(occurrence_id)
    except ValidationError as exc:
        return None, bad_request_response(exc.message, exc.details)

    occurrence = _get_occurrence(tour_id, event_id, occurrence_id)
    if not occurrence:
        return None, error_response(
            "OCCURRENCE_NOT_FOUND", "Occurrence not found.", status_code=404
        )
    event_definition = _get_event_definition(tour_id, event_id) or {}

    registrations: List[Dict[str, Any]] = []
    if event_effects.is_applicant_event(event_definition):
        riders = _applicant_participants(tour_id)
        registered_ids = {
            item["riderId"]
            for item in riders
            if item.get("riderId")
            and item.get("status") != ApplicantStatus.WITHDRAWN.value
        }
    elif event_definition.get("registrationEnabled") is True:
        tour_riders = scan_tour_items("TourRider", tour_id)
        registrations = event_registration.list_registrations(tour_id, occurrence_id)
        registered_ids = {
            item.get("riderId") for item in registrations if item.get("riderId")
        }
        riders = [
            rider for rider in tour_riders if rider.get("riderId") in registered_ids
        ]
    else:
        tour_riders = scan_tour_items("TourRider", tour_id)
        registered_ids = {
            rider.get("riderId")
            for rider in tour_riders
            if rider.get("riderId") and event_registration.is_active_rider(rider)
        }
        riders = tour_riders

    records = _scan_records_for_occurrence(tour_id, occurrence_id)
    return {
        # None for callers who may not see payments.
        "paymentPending": (
            _pending_payment_records(records) if _can_view_payments(event) else None
        ),
        "tourId": tour_id,
        "eventId": event_id,
        "occurrenceId": occurrence_id,
        "occurrence": occurrence,
        "eventDefinition": event_definition,
        "riders": riders,
        "registeredIds": registered_ids,
        "registrations": registrations,
        "records": _counted_records(records),
        "cancelled": [
            record
            for record in records
            if record.get("cancelledAt") and not _is_payment_pending(record)
        ],
    }, None


def _build_event_dashboard_summary(context: Dict[str, Any]) -> Dict[str, Any]:
    event_definition = context["eventDefinition"]
    occurrence = context["occurrence"]
    records = context["records"]
    applicant_event = event_effects.is_applicant_event(event_definition)
    rider_ids = (
        set(context["registeredIds"])
        if applicant_event
        else {
            rider.get("riderId") for rider in context["riders"] if rider.get("riderId")
        }
    )
    activities = [
        activity
        for activity in event_definition.get("activities", []) or []
        if _effective_activity_enabled(occurrence, activity)
    ]

    outstanding = 0
    activity_summaries = []
    for activity in activities:
        activity_id = activity.get("activityId")
        activity_records = [
            record for record in records if record.get("activityId") == activity_id
        ]
        expected_ids = _activity_participant_ids(
            event_definition, activity, context["riders"]
        )
        recorded_riders = {
            record.get("riderId") for record in activity_records
        } & expected_ids
        if activity.get("mandatory"):
            outstanding += len(expected_ids) - len(recorded_riders)
        activity_summaries.append(
            {
                "activityId": activity_id,
                "completed": len(
                    [
                        r
                        for r in activity_records
                        if r.get("outcome") == EventRecordOutcome.COMPLETED.value
                    ]
                ),
                "optedOut": len(
                    [
                        r
                        for r in activity_records
                        if r.get("outcome") == EventRecordOutcome.OPTED_OUT.value
                    ]
                ),
                "flagged": len([r for r in activity_records if r.get("isFlagged")]),
                "pending": len(expected_ids) - len(recorded_riders),
            }
        )
    summary_extra: Dict[str, Any] = {}
    if applicant_event:
        status_counts: Dict[str, int] = {}
        for participant in context["riders"]:
            status = participant.get("status") or ""
            status_counts[status] = status_counts.get(status, 0) + 1
        summary_extra = {
            "participantScope": ParticipantScope.APPLICANT.value,
            "statusCounts": status_counts,
        }
    return {
        **summary_extra,
        "totalRiders": len(rider_ids),
        "registrationEnabled": event_definition.get("registrationEnabled") is True,
        "registeredCount": len(context["registeredIds"]),
        "completedCount": len(
            [
                r
                for r in records
                if r.get("outcome") == EventRecordOutcome.COMPLETED.value
            ]
        ),
        "outstandingMandatoryCount": outstanding,
        "optedOutCount": len(
            [
                r
                for r in records
                if r.get("outcome") == EventRecordOutcome.OPTED_OUT.value
            ]
        ),
        "flaggedCount": len([r for r in records if r.get("isFlagged")]),
        "activities": activity_summaries,
    }


def _event_dashboard_data_version(context: Dict[str, Any]) -> str:
    candidates: List[str] = []
    sources = [
        (context["occurrence"], ("updatedAt", "createdAt")),
        (context["eventDefinition"], ("updatedAt", "createdAt")),
    ]
    sources += [
        (rider, ("updatedAt", "createdAt", "registeredAt"))
        for rider in context["riders"]
    ]
    sources += [(item, ("registeredAt",)) for item in context["registrations"]]
    sources += [
        (record, ("timestamp", "updatedAt", "createdAt", "cancelledAt"))
        for record in context["records"]
        + context["cancelled"]
        + (context["paymentPending"] or [])
    ]
    for item, field_names in sources:
        candidates.extend(item[name] for name in field_names if item.get(name))
    return max(candidates) if candidates else "1970-01-01T00:00:00Z"


def _conditional_dashboard_response(
    event: Dict[str, Any], payload: Dict[str, Any]
) -> Dict[str, Any]:
    etag = f'"{_event_etag(payload)}"'
    headers = event.get("headers") or {}
    request_etag = headers.get("if-none-match") or headers.get("If-None-Match")
    response = (
        not_modified_response() if request_etag == etag else success_response(payload)
    )
    response["headers"]["ETag"] = etag
    return response


def get_event_dashboard(event: Dict[str, Any]) -> Dict[str, Any]:
    context, err = _load_event_dashboard_context(event)
    if err:
        return err
    event_definition = context["eventDefinition"]
    records = context["records"]

    record_status: Dict[Tuple[Any, Any], str] = {}
    for record in records:
        record_status.setdefault(
            (record.get("riderId"), record.get("activityId")),
            record.get("outcome") or EventRecordOutcome.COMPLETED.value,
        )

    profile_keys = [
        {"profileId": rider["profileId"]}
        for rider in context["riders"]
        if rider.get("profileId")
    ]
    profile_map = {
        profile.get("profileId"): profile
        for profile in (
            batch_get_items("RIDER_PROFILE_TABLE", profile_keys) if profile_keys else []
        )
    }

    riders = []
    for rider in context["riders"]:
        rider_id = rider.get("riderId")
        profile = profile_map.get(rider.get("profileId"), {})
        riders.append(
            {
                "riderId": rider_id,
                "participantId": rider_id,
                "profileId": rider.get("profileId"),
                "status": rider.get("status"),
                "name": profile.get("name"),
                "email": profile.get("email"),
                "phone": profile.get("phone"),
                "emergencyContact": build_emergency_contact_from_profile(profile),
                "photoS3Key": profile.get("photoS3Key"),
                "registered": rider_id in context["registeredIds"],
                "activities": [
                    {
                        "activityId": activity.get("activityId"),
                        "status": record_status.get(
                            (rider_id, activity.get("activityId")), "PENDING"
                        ),
                    }
                    for activity in event_definition.get("activities", []) or []
                ],
            }
        )

    if event_effects.is_applicant_event(event_definition):
        for row, participant in zip(riders, context["riders"]):
            row["allocatedRiderId"] = participant.get("allocatedRiderId")
            row["statusLabel"] = applicant_service.status_label(row.get("status"))
    payload = {
        "event": event_definition,
        "occurrence": context["occurrence"],
        "riders": riders,
        "records": records,
        "cancelled": context["cancelled"],
        "summary": _build_event_dashboard_summary(context),
    }
    if context["paymentPending"] is not None:
        payload["paymentPending"] = context["paymentPending"]
    return _conditional_dashboard_response(event, payload)


def get_event_dashboard_progress(event: Dict[str, Any]) -> Dict[str, Any]:
    context, err = _load_event_dashboard_context(event)
    if err:
        return err
    payload = {
        "eventId": context["eventId"],
        "occurrenceId": context["occurrenceId"],
        "records": context["records"],
        "cancelled": context["cancelled"],
        "summary": _build_event_dashboard_summary(context),
        "dataVersion": _event_dashboard_data_version(context),
    }
    if context["paymentPending"] is not None:
        payload["paymentPending"] = context["paymentPending"]
    return _conditional_dashboard_response(event, payload)


def get_rider_progress(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    query_params = event.get("queryStringParameters") or {}
    tour_id = params.get("tourId")
    rider_id = params.get("riderId")
    if not tour_id or not rider_id:
        return bad_request_response("tourId and riderId are required in path")
    try:
        validate_tour_id(tour_id)
        validate_rider_id(rider_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)
    # Rider API: a rider may only read their own progress (403 NOT_OWN_DATA)
    deny = require_own_participant_data(event, tour_id, rider_id)
    if deny:
        return deny
    items = query_tour_items(
        "EventActivityLogs",
        tour_id,
        key_condition_expression="riderId = :riderId",
        expression_values={":riderId": rider_id},
        index_name="RiderTimestampIndex",
    )
    event_filter = query_params.get("eventId")
    if event_filter:
        items = [item for item in items if item.get("eventId") == event_filter]

    def progress_item(item: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "eventId": item.get("eventId"),
            "occurrenceId": item.get("occurrenceId"),
            "activityId": item.get("activityId"),
            "recordId": item.get("recordId"),
            "status": item.get("outcome"),
            "method": item.get("method"),
            "timestamp": item.get("timestamp"),
            **{
                key: item[key]
                for key in ("paymentOrderId", "lateCompletion")
                if key in item
            },
        }

    payload = {
        "items": [progress_item(item) for item in _counted_records(items)],
        "registrations": _rider_registration_statuses(tour_id, rider_id, event_filter),
    }
    if _can_view_payments(event):
        payload["paymentPending"] = [
            progress_item(item) for item in _pending_payment_records(items)
        ]
    return success_response(payload)


def _rider_registration_statuses(
    tour_id: str,
    rider_id: str,
    event_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Effective registration status of one rider for every occurrence (optionally one event)."""
    tour_rider = get_tour_item("TourRider", tour_id, {"riderId": rider_id})
    events = {
        item.get("eventId"): _present_event_definition(item)
        for item in scan_tour_items("Event", tour_id)
        if not event_filter or item.get("eventId") == event_filter
    }
    stored = {
        item.get("occurrenceId"): item
        for item in event_registration.list_rider_registrations(tour_id, rider_id)
    }
    statuses = []
    for occurrence in scan_tour_items("EventOccurrence", tour_id):
        event_definition = events.get(occurrence.get("eventId"))
        if event_definition is None:
            continue
        registration = stored.get(occurrence.get("occurrenceId"))
        statuses.append(
            {
                "eventId": occurrence.get("eventId"),
                "occurrenceId": occurrence.get("occurrenceId"),
                "registrationEnabled": event_definition.get("registrationEnabled")
                is True,
                "registered": event_registration.is_registered(
                    event_definition, tour_rider, registration
                ),
            }
        )
    return sorted(statuses, key=lambda item: item.get("occurrenceId") or "")


def _final_activity_id(
    tour_id: str, event_id: str, occurrence: Dict[str, Any]
) -> Optional[str]:
    event_definition = _get_event_definition(tour_id, event_id) or {}
    enabled_activities = [
        activity
        for activity in event_definition.get("activities", [])
        if _effective_activity_enabled(occurrence, activity)
    ]
    if not enabled_activities:
        return None
    return max(
        enabled_activities, key=lambda activity: activity.get("sequenceNo", 0)
    ).get("activityId")


def _reconciliation_bag_pairs(
    tour_id: str, event_id: str, occurrence: Dict[str, Any]
) -> set:
    """Distinct (riderId, typeCode) bags scanned at the occurrence's final enabled activity."""
    final_activity_id = _final_activity_id(tour_id, event_id, occurrence)
    if not final_activity_id:
        return set()
    records = occurrence_records(tour_id, occurrence["occurrenceId"])
    return {
        (record.get("riderId"), record.get("typeCode"))
        for record in records
        if record.get("activityId") == final_activity_id
        and record.get("typeCode")
        and record.get("outcome") != EventRecordOutcome.OPTED_OUT.value
    }


def get_reconciliation(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    event_id = params.get("eventId")
    occurrence_id = params.get("occurrenceId")
    occurrence = _get_occurrence(tour_id, event_id, occurrence_id)
    if not occurrence:
        return error_response(
            "OCCURRENCE_NOT_FOUND", "Occurrence not found.", status_code=404
        )
    if event_effects.is_applicant_event(_get_event_definition(tour_id, event_id) or {}):
        return error_response(
            "NOT_APPLICABLE",
            "Reconciliation does not apply to registration events.",
            status_code=400,
        )
    linked_occurrence_ref = occurrence.get("linkedOccurrenceRef")
    if not linked_occurrence_ref:
        return error_response(
            "NO_LINKED_OCCURRENCE",
            "Occurrence does not have a linked occurrence.",
            status_code=400,
        )

    linked_event_id = linked_occurrence_ref.split("#", 1)[0]
    linked_occurrence = _get_occurrence(tour_id, linked_event_id, linked_occurrence_ref)
    if not linked_occurrence:
        return error_response(
            "OCCURRENCE_NOT_FOUND", "Occurrence not found.", status_code=404
        )

    loaded_pairs = _reconciliation_bag_pairs(tour_id, event_id, occurrence)
    unloaded_pairs = _reconciliation_bag_pairs(
        tour_id, linked_event_id, linked_occurrence
    )
    missing_rider_ids = sorted(
        {rider_id for rider_id, _ in loaded_pairs - unloaded_pairs}
    )
    return success_response(
        {
            "loadedCount": len(loaded_pairs),
            "unloadedCount": len(unloaded_pairs),
            "missingRiderIds": missing_rider_ids,
        }
    )


def _applicant_activity_eligible(
    activity: Dict[str, Any], participant_status: Optional[str]
) -> bool:
    """Whether the caller may record the activity given their applicant status."""
    if event_effects.effect_of(activity) == ActivityEffect.CREATE_PARTICIPANT.value:
        return participant_status is None
    return bool(participant_status) and participant_status in (
        applicant_service.eligible_statuses(activity)
    )


def get_bootstrap(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    if not tour_id:
        return bad_request_response("tourId is required in path")
    try:
        validate_tour_id(tour_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)

    caller = None
    rider_caller = is_rider_caller(event)
    applicant_only = False
    caller_applicant = None
    if rider_caller:
        caller, caller_error = resolve_caller_tour_rider(event, tour_id)
        # A rider who is not (yet) a tour rider sees only registration events.
        profile_id, caller_applicant, applicant_error = resolve_caller_applicant(
            event, tour_id
        )
        if caller_error:
            if applicant_error:
                return caller_error
            applicant_only = True
        del profile_id

    today = utc_today_iso()
    events = [
        _present_event_definition(item) for item in scan_tour_items("Event", tour_id)
    ]
    if applicant_only:
        events = [item for item in events if event_effects.is_applicant_event(item)]
    events_by_id = {item.get("eventId"): item for item in events}
    occurrences = [
        _present_occurrence(item)
        for item in scan_tour_items("EventOccurrence", tour_id)
    ]
    filtered_occurrences = [
        occurrence
        for occurrence in occurrences
        if occurrence.get("status")
        in {EventOccurrenceStatus.ACTIVE.value, EventOccurrenceStatus.PLANNED.value}
        and occurrence.get("endDate", "") >= today
        and occurrence.get("eventId") in events_by_id
    ]
    caller_registrations = {}
    if caller:
        caller_registrations = {
            item.get("occurrenceId"): item
            for item in event_registration.list_rider_registrations(
                tour_id, caller["riderId"]
            )
        }
    for occurrence in filtered_occurrences:
        event_definition = events_by_id.get(occurrence.get("eventId")) or {}
        applicant_event = event_effects.is_applicant_event(event_definition)
        participant_status = (caller_applicant or {}).get("status")
        activity_states = []
        for activity in event_definition.get("activities", []) or []:
            window = event_schedule.activity_window(occurrence, activity)
            state = {
                "activityId": activity.get("activityId"),
                "selfServiceAllowed": _activity_self_service(
                    event_definition, occurrence, activity
                ),
                "opensOn": window[0],
                "closesOn": window[1],
                "windowOpen": event_schedule.is_within(today, window),
            }
            payment = event_payments.bootstrap_payment(activity)
            if payment:
                state["payment"] = payment
            if activity.get("inputFields"):
                state["enabledInputOptions"] = event_effects.enabled_input_options(
                    activity, _find_override(occurrence, activity.get("activityId"))
                )
            if applicant_event and rider_caller:
                state["eligible"] = _applicant_activity_eligible(
                    activity, participant_status
                )
            activity_states.append(state)
        occurrence["activitySelfService"] = activity_states
        if applicant_event and rider_caller:
            occurrence["participant"] = (
                {
                    "preRegistrationId": caller_applicant.get("preRegistrationId"),
                    "status": participant_status,
                    "statusLabel": applicant_service.status_label(participant_status),
                    "riderId": caller_applicant.get("riderId"),
                }
                if caller_applicant
                else None
            )
        if caller and not applicant_event:
            occurrence["registered"] = event_registration.is_registered(
                event_definition,
                caller["tourRider"],
                caller_registrations.get(occurrence.get("occurrenceId")),
            )
    tour_riders = [] if applicant_only else scan_tour_items("TourRider", tour_id)
    if caller:
        tour_riders = [
            rider for rider in tour_riders if rider.get("riderId") == caller["riderId"]
        ]
    rider_baggage_status = [
        {
            "riderId": rider.get("riderId"),
            "baggageStatus": rider.get("baggageStatus", BaggageStatus.ACTIVE.value),
            "baggageReleasedAt": rider.get("baggageReleasedAt"),
        }
        for rider in tour_riders
    ]
    hotel_stays_today = (
        []
        if applicant_only
        else query_tour_items(
            "RoomAllocation",
            tour_id,
            key_condition_expression="stayDate = :stayDate",
            expression_values={":stayDate": today},
        )
    )
    if caller:
        hotel_stays_today = [
            stay
            for stay in hotel_stays_today
            if stay.get("riderId") == caller["riderId"]
        ]
    payload = {
        "events": sorted(events, key=lambda item: item.get("eventId", "")),
        "activeOccurrences": sorted(
            filtered_occurrences,
            key=lambda item: (item.get("date", ""), item.get("dateSeq", "")),
        ),
        "riderBaggageStatus": rider_baggage_status,
        "hotelStaysToday": hotel_stays_today,
    }
    etag = _event_etag(payload)
    request_etag = (event.get("headers") or {}).get("if-none-match")
    if request_etag == etag:
        return not_modified_response()
    response = success_response(payload)
    response["headers"]["ETag"] = etag
    return response


def list_hotels(event: Dict[str, Any]) -> Dict[str, Any]:
    tour_id = (event.get("pathParameters") or {}).get("tourId")
    if not tour_id:
        return bad_request_response("tourId is required in path")
    items = [
        item
        for item in scan_tour_items("Hotel", tour_id)
        if str(item.get("hotelId", "")).startswith("HTL-")
    ]
    return success_response(
        {"items": sorted(items, key=lambda item: item.get("hotelId", ""))}
    )


def create_hotel(event: Dict[str, Any]) -> Dict[str, Any]:
    tour_id = (event.get("pathParameters") or {}).get("tourId")
    body, err = parse_body(event)
    if err:
        return err
    try:
        validate_required_fields(body, ["hotelId", "name", "city", "address"])
        validate_tour_id(tour_id)
        validate_hotel_id(body["hotelId"])
    except ValidationError as exc:
        return error_response(
            "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
        )
    item = Hotel(
        hotelId=body["hotelId"],
        name=body["name"],
        city=body["city"],
        address=body["address"],
        contact=body.get("contact"),
        notes=body.get("notes"),
    ).to_dict()
    try:
        put_tour_item(
            "Hotel", tour_id, item, condition_expression="attribute_not_exists(hotelId)"
        )
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        ):
            return error_response(
                "HOTEL_ALREADY_EXISTS",
                "A hotel with this ID already exists.",
                status_code=409,
            )
        return internal_error_response("Failed to create hotel")
    return success_response(item, status_code=201)


def update_hotel(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    hotel_id = params.get("hotelId")
    body, err = parse_body(event)
    if err:
        return err
    item = get_tour_item("Hotel", tour_id, {"hotelId": hotel_id})
    if not item:
        return error_response("HOTEL_NOT_FOUND", "Hotel not found.", status_code=404)
    for field in ("name", "city", "address", "contact", "notes"):
        if field in body:
            item[field] = body.get(field)
    item["updatedAt"] = utc_now_iso()
    put_tour_item(
        "Hotel", tour_id, item, condition_expression="attribute_exists(hotelId)"
    )
    return success_response(item)


def get_hotel_stays(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    query_params = event.get("queryStringParameters") or {}
    tour_id = params.get("tourId")
    rider_id = params.get("riderId")
    hotel_id = params.get("hotelId")
    date = query_params.get("date") or params.get("stayDate")
    try:
        validate_tour_id(tour_id)
        if rider_id:
            validate_rider_id(rider_id)
        if hotel_id:
            validate_hotel_id(hotel_id)
        if date:
            validate_iso_date(date, "date")
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)

    if rider_id:
        items = query_tour_items(
            "RoomAllocation",
            tour_id,
            key_condition_expression="riderId = :riderId",
            expression_values={":riderId": rider_id},
            index_name="RiderIdIndex",
        )
    elif hotel_id:
        if not get_tour_item("Hotel", tour_id, {"hotelId": hotel_id}):
            return error_response(
                "HOTEL_NOT_FOUND", "Hotel not found.", status_code=404
            )
        items = query_tour_items(
            "RoomAllocation",
            tour_id,
            key_condition_expression="hotelId = :hotelId",
            expression_values={":hotelId": hotel_id},
            index_name="HotelDateIndex",
        )
        if date:
            items = [item for item in items if item.get("stayDate") == date]
        items = sorted(
            items, key=lambda item: (item.get("roomNo", ""), item.get("riderId", ""))
        )
    else:
        if not date:
            return error_response(
                "VALIDATION_ERROR", "date query parameter is required", status_code=400
            )
        items = query_tour_items(
            "RoomAllocation",
            tour_id,
            key_condition_expression="stayDate = :stayDate",
            expression_values={":stayDate": date},
        )
    return success_response({"items": items})


def _validate_room_allocation_group(
    tour_id: str,
    stay_date: str,
    rider_id: str,
    hotel_id: str,
    room_no: str,
    room_capacity: int,
    sharing_with: List[str],
) -> Optional[Dict[str, Any]]:
    existing_same_date = query_tour_items(
        "RoomAllocation",
        tour_id,
        key_condition_expression="stayDate = :stayDate",
        expression_values={":stayDate": stay_date},
    )
    room_occupants = [
        item
        for item in existing_same_date
        if item.get("hotelId") == hotel_id
        and item.get("roomNo") == room_no
        and item.get("riderId") != rider_id
    ]
    expected_group = set([rider_id, *sharing_with])
    for occupant in room_occupants:
        occupant_rider_id = occupant.get("riderId")
        if occupant_rider_id not in expected_group:
            return error_response(
                "ROOM_CLASH",
                f"Room {room_no} is already allocated to another rider on this date.",
                status_code=409,
            )
        if (
            occupant.get("roomCapacity", 2) != room_capacity
            or occupant.get("hotelId") != hotel_id
            or occupant.get("roomNo") != room_no
        ):
            return error_response(
                "NON_RECIPROCAL_SHARING",
                "The paired rider's record does not confirm this room sharing.",
                status_code=409,
            )
        reciprocal = set(occupant.get("sharingWith") or [])
        if rider_id not in reciprocal:
            return error_response(
                "NON_RECIPROCAL_SHARING",
                "The paired rider's record does not confirm this room sharing.",
                status_code=409,
            )
    if len(expected_group) > room_capacity:
        return error_response(
            "ROOM_CAPACITY_EXCEEDED",
            f"Room {room_no} cannot hold more than {room_capacity} riders on this date.",
            status_code=409,
        )
    for paired_rider_id in sharing_with:
        paired = get_tour_item(
            "RoomAllocation",
            tour_id,
            {"stayDate": stay_date, "riderId": paired_rider_id},
        )
        if paired and (
            paired.get("hotelId") != hotel_id
            or paired.get("roomNo") != room_no
            or paired.get("roomCapacity", 2) != room_capacity
            or rider_id not in (paired.get("sharingWith") or [])
        ):
            return error_response(
                "NON_RECIPROCAL_SHARING",
                "The paired rider's record does not confirm this room sharing.",
                status_code=409,
            )
    return None


def upsert_hotel_stay(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    stay_date = params.get("stayDate")
    rider_id = params.get("riderId")
    body, err = parse_body(event)
    if err:
        return err
    try:
        validate_tour_id(tour_id)
        validate_iso_date(stay_date, "stayDate")
        validate_rider_id(rider_id)
        validate_required_fields(body, ["hotelId", "roomNo"])
        validate_hotel_id(body["hotelId"])
        validate_sharing_with(body.get("sharingWith", []))
    except ValidationError as exc:
        return error_response(
            "VALIDATION_ERROR", exc.message, status_code=400, details=exc.details
        )
    if not get_tour_item("TourRider", tour_id, {"riderId": rider_id}):
        return error_response("RIDER_NOT_FOUND", "Rider not found.", status_code=404)
    if not get_tour_item("Hotel", tour_id, {"hotelId": body["hotelId"]}):
        return error_response("HOTEL_NOT_FOUND", "Hotel not found.", status_code=404)
    room_capacity = int(body.get("roomCapacity", 2))
    if room_capacity not in {2, 3}:
        return error_response(
            "VALIDATION_ERROR", "roomCapacity must be 2 or 3", status_code=400
        )
    sharing_with = body.get("sharingWith") or []
    conflict = _validate_room_allocation_group(
        tour_id,
        stay_date,
        rider_id,
        body["hotelId"],
        body["roomNo"],
        room_capacity,
        sharing_with,
    )
    if conflict:
        return conflict
    now = utc_now_iso()
    item = RoomAllocation(
        stayDate=stay_date,
        riderId=rider_id,
        hotelId=body["hotelId"],
        roomNo=body["roomNo"],
        roomCapacity=room_capacity,
        sharingWith=sharing_with,
        source="MANUAL",
        checkInDate=body.get("checkInDate"),
        checkOutDate=body.get("checkOutDate"),
        updatedBy=get_claim(event, "sub"),
        createdAt=now,
        updatedAt=now,
    ).to_dict()
    existing = get_tour_item(
        "RoomAllocation", tour_id, {"stayDate": stay_date, "riderId": rider_id}
    )
    if existing:
        item["createdAt"] = existing.get("createdAt", now)
    put_tour_item("RoomAllocation", tour_id, item)
    return success_response(item)


def _next_upload_id() -> str:
    return f"UPL-{uuid.uuid4().int % 1000000000000:012d}"


def presign_hotel_upload(event: Dict[str, Any]) -> Dict[str, Any]:
    tour_id = (event.get("pathParameters") or {}).get("tourId")
    if not tour_id:
        return bad_request_response("tourId is required in path")
    bucket_name = os.environ.get("ARTIFACTS_BUCKET")
    if not bucket_name:
        return internal_error_response("Artifacts bucket not configured")
    status_item = None
    upload_id = None
    s3_key = None
    for _ in range(10):
        upload_id = _next_upload_id()
        s3_key = f"tours/{tour_id}/uploads/hotel-allocation/{upload_id}.csv"
        now = utc_now_iso()
        status_item = {
            "hotelId": f"UPLOAD#{upload_id}",
            "entityType": "UPLOAD_STATUS",
            "uploadId": upload_id,
            "status": HotelUploadStatus.PENDING.value,
            "rowCount": 0,
            "errorCount": 0,
            "errors": [],
            "appliedCount": 0,
            "processedAt": None,
            "s3Key": s3_key,
            "createdBy": get_claim(event, "sub") or None,
            "createdAt": now,
            "updatedAt": now,
        }
        try:
            put_tour_item(
                "Hotel",
                tour_id,
                status_item,
                condition_expression="attribute_not_exists(hotelId)",
            )
            break
        except ClientError as exc:
            if (
                exc.response.get("Error", {}).get("Code")
                != "ConditionalCheckFailedException"
            ):
                raise
            status_item = None
    else:
        return internal_error_response("Unable to allocate upload identifier")

    presigned_url = s3_client.generate_presigned_url(
        "put_object",
        Params={"Bucket": bucket_name, "Key": s3_key, "ContentType": "text/csv"},
        ExpiresIn=900,
    )
    return success_response(
        {
            "uploadId": upload_id,
            "uploadUrl": presigned_url,
            "s3Key": s3_key,
            "expiresIn": 900,
        }
    )


def get_hotel_upload_status(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    upload_id = params.get("uploadId")
    try:
        validate_upload_id(upload_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)
    item = get_tour_item("Hotel", tour_id, {"hotelId": f"UPLOAD#{upload_id}"})
    if not item:
        return error_response("UPLOAD_NOT_FOUND", "Upload not found.", status_code=404)
    return success_response(
        {
            "uploadId": item.get("uploadId"),
            "status": item.get("status"),
            "rowCount": item.get("rowCount", 0),
            "errorCount": item.get("errorCount", 0),
            "errors": item.get("errors", []),
            "appliedCount": item.get("appliedCount", 0),
            "processedAt": item.get("processedAt"),
        }
    )


# ---------------------------------------------------------------------------
# Hotel allocation CSV processor (S3 -> EventBridge -> Lambda), §8.22a/§8.22b
# ---------------------------------------------------------------------------

HOTEL_UPLOAD_KEY_PATTERN = re.compile(
    r"^tours/(?P<tourId>[a-zA-Z0-9][a-zA-Z0-9_.\-]{2,49})/uploads/hotel-allocation/(?P<uploadId>UPL-\d{6,12})\.csv$"
)
HOTEL_UPLOAD_CONFIG_DEFAULTS: Dict[str, int] = {
    "maxFileSizeBytes": 1048576,
    "maxDataRows": 500,
    "maxStayDates": 31,
    "maxStoredErrors": 200,
    "timeReserveSeconds": 20,
}
HOTEL_UPLOAD_COLUMNS = {
    "riderid": "riderId",
    "hotelid": "hotelId",
    "roomno": "roomNo",
    "roomcapacity": "roomCapacity",
    "sharingwith": "sharingWith",
}
HOTEL_UPLOAD_DIRECTIVES = {
    "staydates": "stayDates",
    "startdate": "startDate",
    "nights": "nights",
    "hotelid": "hotelId",
}
HOTEL_UPLOAD_DIRECTIVE_PATTERN = re.compile(r"^#\s*([A-Za-z]+)\s*=\s*(.*)$")
ROOM_NO_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/\-]{0,9}$")
TRANSACT_MAX_ITEMS = 100
INELIGIBLE_RIDER_STATUSES = {
    TourRiderStatus.WITHDRAWN.value,
    TourRiderStatus.EXITED.value,
}
FILE_LEVEL_ROW = 0
NOTHING_CHANGED = "No allocations were changed"


class HotelUploadDeadline(Exception):
    """Remaining Lambda time dropped below the configured reserve."""


class HotelUploadRejected(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _upload_error(row: int, code: str, message: str) -> Dict[str, Any]:
    return {"row": row, "code": code, "message": message}


def _clip(value: Any, limit: int = 40) -> str:
    text = str(value)
    return text if len(text) <= limit else f"{text[:limit]}..."


def _passes(validator, value: Any) -> bool:
    try:
        validator(value)
    except (ValidationError, TypeError):
        return False
    return True


def _get_hotel_upload_config() -> Dict[str, int]:
    config = dict(HOTEL_UPLOAD_CONFIG_DEFAULTS)
    try:
        item = get_item(
            "APP_CONFIG_TABLE", {"configType": "HOTEL_UPLOAD", "configId": "PROCESSING"}
        )
    except (ClientError, ValueError):
        logger.warning(
            "HOTEL_UPLOAD/PROCESSING config unreadable; using defaults", exc_info=True
        )
        return config
    if not item or item.get("enabled") is not True:
        logger.warning(
            "HOTEL_UPLOAD/PROCESSING config missing or disabled; using defaults"
        )
        return config
    overrides = item.get("config") or {}
    for name in HOTEL_UPLOAD_CONFIG_DEFAULTS:
        if name not in overrides:
            continue
        try:
            value = int(overrides[name])
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            config[name] = value
        else:
            logger.warning(
                "Invalid HOTEL_UPLOAD config %s=%r; using default",
                name,
                overrides[name],
            )
    return config


def _ensure_time_remaining(context: Any, reserve_seconds: int) -> None:
    if (
        context is not None
        and context.get_remaining_time_in_millis() < reserve_seconds * 1000
    ):
        raise HotelUploadDeadline()


def _parse_hotel_upload_key(
    bucket: Optional[str], key: Optional[str]
) -> Optional[Tuple[str, str, str]]:
    if not bucket or not key or bucket != os.environ.get("ARTIFACTS_BUCKET"):
        return None
    object_key = unquote_plus(key)
    match = HOTEL_UPLOAD_KEY_PATTERN.fullmatch(object_key)
    if not match:
        return None
    return match.group("tourId"), match.group("uploadId"), object_key


def _hotel_upload_snapshot_key(tour_id: str, upload_id: str) -> str:
    return f"tours/{tour_id}/uploads/hotel-allocation/{upload_id}.snapshot.json"


def _update_upload_status(
    tour_id: str, upload_id: str, fields: Dict[str, Any], expected_status: str
) -> bool:
    """Conditionally SET fields on the upload status record; False if the status no longer matches."""
    names = {"#status": "status"}
    values: Dict[str, Any] = {":expected": expected_status}
    assignments = []
    for index, (name, value) in enumerate(fields.items()):
        names[f"#f{index}"] = name
        values[f":v{index}"] = value
        assignments.append(f"#f{index} = :v{index}")
    try:
        get_tour_table("Hotel", tour_id).update_item(
            Key={"hotelId": f"UPLOAD#{upload_id}"},
            UpdateExpression="SET " + ", ".join(assignments),
            ConditionExpression="#status = :expected",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        ):
            return False
        raise
    return True


def _reject_upload(
    tour_id: str,
    upload_id: str,
    errors: List[Dict[str, Any]],
    max_stored_errors: int,
    row_count: Optional[int] = None,
) -> Dict[str, Any]:
    unique: List[Dict[str, Any]] = []
    seen = set()
    for error in sorted(errors, key=lambda entry: entry["row"]):
        marker = (error["row"], error["code"], error["message"])
        if marker not in seen:
            seen.add(marker)
            unique.append(error)
    now = utc_now_iso()
    fields: Dict[str, Any] = {
        "status": HotelUploadStatus.REJECTED.value,
        "errorCount": len(unique),
        "errors": unique[:max_stored_errors],
        "appliedCount": 0,
        "processedAt": now,
        "updatedAt": now,
    }
    if row_count is not None:
        fields["rowCount"] = row_count
    _update_upload_status(
        tour_id, upload_id, fields, HotelUploadStatus.VALIDATING.value
    )
    logger.info(
        "Hotel upload %s/%s rejected with %d error(s)", tour_id, upload_id, len(unique)
    )
    return {
        "status": HotelUploadStatus.REJECTED.value,
        "tourId": tour_id,
        "uploadId": upload_id,
    }


def _read_hotel_upload_file(
    bucket: str, key: str, max_bytes: int
) -> Tuple[str, List[Dict[str, Any]]]:
    obj = s3_client.get_object(Bucket=bucket, Key=key)
    size = int(obj.get("ContentLength", 0))
    if size > max_bytes:
        obj["Body"].close()
        return "", [
            _upload_error(
                FILE_LEVEL_ROW,
                "FILE_TOO_LARGE",
                f"File is {size} bytes; the maximum is {max_bytes} bytes.",
            )
        ]
    try:
        return obj["Body"].read().decode("utf-8-sig"), []
    except UnicodeDecodeError:
        return "", [
            _upload_error(
                FILE_LEVEL_ROW, "INVALID_ENCODING", "File must be a UTF-8 encoded CSV."
            )
        ]


def _parse_hotel_upload_header(
    cells: List[str], line_no: int
) -> Tuple[List[str], List[Dict[str, Any]]]:
    columns: List[str] = []
    errors: List[Dict[str, Any]] = []
    for cell in cells:
        canonical = HOTEL_UPLOAD_COLUMNS.get(cell.lower())
        if not canonical:
            errors.append(
                _upload_error(
                    line_no, "INVALID_HEADER", f"Unknown column '{_clip(cell)}'."
                )
            )
        elif canonical in columns:
            errors.append(
                _upload_error(
                    line_no, "INVALID_HEADER", f"Duplicate column '{canonical}'."
                )
            )
        else:
            columns.append(canonical)
    for required in ("riderId", "roomNo"):
        if required not in columns:
            errors.append(
                _upload_error(
                    line_no, "INVALID_HEADER", f"Missing required column '{required}'."
                )
            )
    return columns, errors


def _parse_hotel_upload_csv(
    text: str,
) -> Tuple[
    Dict[str, Tuple[int, str]],
    List[str],
    List[Tuple[int, List[str]]],
    List[Dict[str, Any]],
]:
    """Split the file into directives, header columns and data rows, keeping physical line numbers."""
    directives: Dict[str, Tuple[int, str]] = {}
    columns: Optional[List[str]] = None
    rows: List[Tuple[int, List[str]]] = []
    errors: List[Dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            match = (
                HOTEL_UPLOAD_DIRECTIVE_PATTERN.match(stripped)
                if columns is None
                else None
            )
            if match and match.group(1).lower() in HOTEL_UPLOAD_DIRECTIVES:
                directives[HOTEL_UPLOAD_DIRECTIVES[match.group(1).lower()]] = (
                    line_no,
                    match.group(2).strip(),
                )
            continue
        try:
            cells = [cell.strip() for cell in next(csv.reader([line]))]
        except csv.Error:
            errors.append(
                _upload_error(
                    line_no, "MALFORMED_ROW", "Row could not be parsed as CSV."
                )
            )
            continue
        if columns is None:
            columns, header_errors = _parse_hotel_upload_header(cells, line_no)
            if header_errors:
                errors.extend(header_errors)
                return directives, columns, rows, errors
            continue
        rows.append((line_no, cells))
    if columns is None:
        errors.append(
            _upload_error(FILE_LEVEL_ROW, "INVALID_HEADER", "Header row is missing.")
        )
    return directives, columns or [], rows, errors


def _resolve_stay_dates(
    directives: Dict[str, Tuple[int, str]], max_stay_dates: int
) -> Tuple[List[str], List[Dict[str, Any]]]:
    stay_dates = directives.get("stayDates")
    start_date = directives.get("startDate")
    nights = directives.get("nights")
    errors: List[Dict[str, Any]] = []
    dates: List[str] = []
    if stay_dates and (start_date or nights):
        return [], [
            _upload_error(
                stay_dates[0],
                "INVALID_STAY_DATES",
                "Use either stayDates or startDate with nights, not both.",
            )
        ]
    if stay_dates:
        line_no, value = stay_dates
        for raw in value.split(","):
            stay_date = raw.strip()
            if not stay_date:
                continue
            if not _passes(validate_iso_date, stay_date):
                errors.append(
                    _upload_error(
                        line_no,
                        "INVALID_STAY_DATES",
                        f"Invalid stay date '{_clip(stay_date)}'. Expected YYYY-MM-DD.",
                    )
                )
            elif stay_date not in dates:
                dates.append(stay_date)
    elif start_date or nights:
        if not (start_date and nights):
            line_no = (start_date or nights)[0]
            return [], [
                _upload_error(
                    line_no,
                    "INVALID_STAY_DATES",
                    "startDate and nights must be provided together.",
                )
            ]
        if not _passes(validate_iso_date, start_date[1]):
            errors.append(
                _upload_error(
                    start_date[0],
                    "INVALID_STAY_DATES",
                    f"Invalid startDate '{_clip(start_date[1])}'. Expected YYYY-MM-DD.",
                )
            )
        if not nights[1].isdigit() or int(nights[1]) < 1:
            errors.append(
                _upload_error(
                    nights[0],
                    "INVALID_STAY_DATES",
                    "nights must be a positive whole number.",
                )
            )
        if not errors:
            first = calendar_date.fromisoformat(start_date[1])
            count = min(int(nights[1]), max_stay_dates + 1)
            dates = [
                (first + timedelta(days=offset)).isoformat() for offset in range(count)
            ]
    else:
        return [], [
            _upload_error(
                FILE_LEVEL_ROW,
                "MISSING_STAY_DATES",
                "Add '# stayDates=YYYY-MM-DD,...' or '# startDate=YYYY-MM-DD' with '# nights=N' before the header row.",
            )
        ]
    if not errors and not dates:
        errors.append(
            _upload_error(
                (stay_dates or (FILE_LEVEL_ROW,))[0],
                "MISSING_STAY_DATES",
                "stayDates does not contain any dates.",
            )
        )
    if len(dates) > max_stay_dates:
        errors.append(
            _upload_error(
                FILE_LEVEL_ROW,
                "TOO_MANY_STAY_DATES",
                f"A file can cover at most {max_stay_dates} stay dates.",
            )
        )
    return sorted(dates), errors


def _validate_hotel_upload_rows(
    rows: List[Tuple[int, List[str]]],
    columns: List[str],
    directives: Dict[str, Tuple[int, str]],
    riders: Dict[str, Dict[str, Any]],
    hotel_ids: set,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Phase 1: per-row structural and reference checks; every failing row is reported."""
    errors: List[Dict[str, Any]] = []
    records: List[Dict[str, Any]] = []
    default_hotel = None
    if "hotelId" in directives:
        line_no, default_hotel = directives["hotelId"]
        if not _passes(validate_hotel_id, default_hotel):
            errors.append(
                _upload_error(
                    line_no,
                    "INVALID_HOTEL_ID",
                    f"Invalid default hotelId '{_clip(default_hotel)}'.",
                )
            )
        elif default_hotel not in hotel_ids:
            errors.append(
                _upload_error(
                    line_no,
                    "UNKNOWN_HOTEL_ID",
                    f"Default hotel {default_hotel} does not exist in this tour.",
                )
            )

    for line_no, cells in rows:
        if len(cells) > len(columns):
            errors.append(
                _upload_error(
                    line_no,
                    "MALFORMED_ROW",
                    f"Row has {len(cells)} values but the header has {len(columns)} columns.",
                )
            )
            continue
        values = dict(zip(columns, cells + [""] * (len(columns) - len(cells))))

        rider_id = values.get("riderId", "")
        if not rider_id:
            errors.append(
                _upload_error(line_no, "MISSING_RIDER_ID", "riderId is required.")
            )
        elif not _passes(validate_rider_id, rider_id):
            errors.append(
                _upload_error(
                    line_no, "INVALID_RIDER_ID", f"Invalid riderId '{_clip(rider_id)}'."
                )
            )
        elif rider_id not in riders:
            errors.append(
                _upload_error(
                    line_no,
                    "UNKNOWN_RIDER_ID",
                    f"Rider {rider_id} is not registered for this tour.",
                )
            )
        elif riders[rider_id].get("status") in INELIGIBLE_RIDER_STATUSES:
            errors.append(
                _upload_error(
                    line_no,
                    "RIDER_NOT_ELIGIBLE",
                    f"Rider {rider_id} is {riders[rider_id].get('status')} and cannot be allocated.",
                )
            )

        row_hotel = values.get("hotelId", "")
        hotel_id = row_hotel or default_hotel
        if not hotel_id:
            errors.append(
                _upload_error(
                    line_no,
                    "MISSING_HOTEL_ID",
                    "hotelId is required when no default '# hotelId=' is set.",
                )
            )
        elif row_hotel and not _passes(validate_hotel_id, row_hotel):
            errors.append(
                _upload_error(
                    line_no,
                    "INVALID_HOTEL_ID",
                    f"Invalid hotelId '{_clip(row_hotel)}'.",
                )
            )
        elif row_hotel and row_hotel not in hotel_ids:
            errors.append(
                _upload_error(
                    line_no,
                    "UNKNOWN_HOTEL_ID",
                    f"Hotel {row_hotel} does not exist in this tour.",
                )
            )

        room_no = values.get("roomNo", "")
        if not room_no:
            errors.append(
                _upload_error(line_no, "MISSING_ROOM_NO", "roomNo is required.")
            )
        elif not ROOM_NO_PATTERN.match(room_no):
            errors.append(
                _upload_error(
                    line_no, "INVALID_ROOM_NO", f"Invalid roomNo '{_clip(room_no)}'."
                )
            )

        raw_capacity = values.get("roomCapacity", "")
        capacity = (
            int(raw_capacity)
            if raw_capacity.isdigit()
            else (2 if not raw_capacity else None)
        )
        if capacity not in (2, 3):
            errors.append(
                _upload_error(
                    line_no, "INVALID_ROOM_CAPACITY", "roomCapacity must be 2 or 3."
                )
            )
            capacity = None

        sharing_with = [
            rider.strip()
            for rider in values.get("sharingWith", "").split(";")
            if rider.strip()
        ]
        invalid_mates = [
            mate for mate in sharing_with if not _passes(validate_rider_id, mate)
        ]
        if invalid_mates:
            errors.append(
                _upload_error(
                    line_no,
                    "INVALID_SHARING_WITH",
                    f"Invalid rider ID(s) in sharingWith: {_clip(', '.join(invalid_mates))}.",
                )
            )
        elif rider_id in sharing_with:
            errors.append(
                _upload_error(
                    line_no,
                    "INVALID_SHARING_WITH",
                    "A rider cannot share a room with themselves.",
                )
            )
        elif len(set(sharing_with)) != len(sharing_with):
            errors.append(
                _upload_error(
                    line_no,
                    "INVALID_SHARING_WITH",
                    "sharingWith contains duplicate rider IDs.",
                )
            )
        elif capacity and len(sharing_with) > capacity - 1:
            errors.append(
                _upload_error(
                    line_no,
                    "ROOM_CAPACITY_EXCEEDED",
                    f"A room of capacity {capacity} can have at most {capacity - 1} room-mate(s).",
                )
            )

        records.append(
            {
                "row": line_no,
                "riderId": rider_id,
                "hotelId": hotel_id,
                "roomNo": room_no,
                "roomCapacity": capacity,
                "sharingWith": sharing_with,
            }
        )
    return records, errors


def _check_hotel_upload_room_rules(
    stay_date: str, merged: Dict[str, Dict[str, Any]], file_rows: Dict[str, int]
) -> List[Dict[str, Any]]:
    """Reciprocity, consistency, clash and capacity rules (§5.4) over file rows merged with existing data."""
    errors: List[Dict[str, Any]] = []
    rooms: Dict[Tuple[Any, Any], List[str]] = {}
    for rider_id, allocation in merged.items():
        rooms.setdefault(
            (allocation.get("hotelId"), allocation.get("roomNo")), []
        ).append(rider_id)

    def same_room(first: Dict[str, Any], second: Dict[str, Any]) -> bool:
        return (
            first.get("hotelId") == second.get("hotelId")
            and first.get("roomNo") == second.get("roomNo")
            and int(first.get("roomCapacity", 2)) == int(second.get("roomCapacity", 2))
        )

    for rider_id, row in file_rows.items():
        allocation = merged[rider_id]
        capacity = int(allocation["roomCapacity"])
        where = f"room {allocation['roomNo']} at {allocation['hotelId']} on {stay_date}"
        for mate in allocation["sharingWith"]:
            mate_allocation = merged.get(mate)
            if not mate_allocation:
                errors.append(
                    _upload_error(
                        row,
                        "NON_RECIPROCAL_SHARING",
                        f"{mate} has no allocation on {stay_date}; add {mate} to {where}.",
                    )
                )
            elif not same_room(allocation, mate_allocation):
                errors.append(
                    _upload_error(
                        row,
                        "NON_RECIPROCAL_SHARING",
                        f"{mate} is in room {mate_allocation.get('roomNo')} at {mate_allocation.get('hotelId')} "
                        f"(capacity {int(mate_allocation.get('roomCapacity', 2))}) on {stay_date}, not {where} (capacity {capacity}).",
                    )
                )
            elif rider_id not in (mate_allocation.get("sharingWith") or []):
                errors.append(
                    _upload_error(
                        row,
                        "NON_RECIPROCAL_SHARING",
                        f"{mate} does not list {rider_id} in sharingWith on {stay_date}.",
                    )
                )
        occupants = rooms[(allocation["hotelId"], allocation["roomNo"])]
        for other in occupants:
            if other != rider_id and other not in allocation["sharingWith"]:
                errors.append(
                    _upload_error(
                        row,
                        "ROOM_CLASH",
                        f"{where[0].upper()}{where[1:]} is also allocated to {other}.",
                    )
                )
        if len(occupants) > capacity:
            errors.append(
                _upload_error(
                    row,
                    "ROOM_CAPACITY_EXCEEDED",
                    f"{len(occupants)} riders are allocated to {where}; capacity is {capacity}.",
                )
            )

    for rider_id, allocation in merged.items():
        if rider_id in file_rows:
            continue
        for mate in allocation.get("sharingWith") or []:
            if mate not in file_rows:
                continue
            mate_allocation = merged[mate]
            if (
                not same_room(allocation, mate_allocation)
                or rider_id not in mate_allocation["sharingWith"]
            ):
                errors.append(
                    _upload_error(
                        file_rows[mate],
                        "NON_RECIPROCAL_SHARING",
                        f"{rider_id} still lists {mate} as a room-mate in room {allocation.get('roomNo')} at "
                        f"{allocation.get('hotelId')} on {stay_date}; include {rider_id} in the file or update that allocation first.",
                    )
                )
    return errors


def _validate_hotel_upload_batch(
    tour_id: str, records: List[Dict[str, Any]], stay_dates: List[str], check_time
) -> Tuple[Dict[Tuple[str, str], Dict[str, Any]], List[Dict[str, Any]]]:
    """Phase 2: cross-row and existing-data checks; returns existing items keyed by (stayDate, riderId)."""
    errors: List[Dict[str, Any]] = []
    file_rows: Dict[str, int] = {}
    for record in records:
        first_row = file_rows.get(record["riderId"])
        if first_row is not None:
            errors.append(
                _upload_error(
                    record["row"],
                    "DUPLICATE_RIDER_FOR_DATE",
                    f"Rider {record['riderId']} already appears on row {first_row}; a rider can have one allocation per stay date.",
                )
            )
        else:
            file_rows[record["riderId"]] = record["row"]
    if errors:
        return {}, errors

    existing: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for stay_date in stay_dates:
        check_time()
        items = query_tour_items(
            "RoomAllocation",
            tour_id,
            key_condition_expression="stayDate = :stayDate",
            expression_values={":stayDate": stay_date},
        )
        merged: Dict[str, Dict[str, Any]] = {}
        for item in items:
            existing[(stay_date, item["riderId"])] = item
            merged[item["riderId"]] = item
        for record in records:
            merged[record["riderId"]] = record
        errors.extend(_check_hotel_upload_room_rules(stay_date, merged, file_rows))
    return existing, errors


def _build_hotel_upload_items(
    records: List[Dict[str, Any]],
    stay_dates: List[str],
    existing: Dict[Tuple[str, str], Dict[str, Any]],
    upload_id: str,
    updated_by: Optional[str],
) -> List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]]:
    now = utc_now_iso()
    entries = []
    for stay_date in stay_dates:
        for record in records:
            previous = existing.get((stay_date, record["riderId"]))
            item = RoomAllocation(
                stayDate=stay_date,
                riderId=record["riderId"],
                hotelId=record["hotelId"],
                roomNo=record["roomNo"],
                roomCapacity=record["roomCapacity"],
                sharingWith=record["sharingWith"],
                source="UPLOAD",
                uploadId=upload_id,
                createdAt=(previous or {}).get("createdAt", now),
                updatedAt=now,
                updatedBy=updated_by,
            ).to_dict()
            entries.append((item, previous))
    return entries


def _json_number(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"Unsupported type {type(value).__name__}")


def _write_hotel_upload_snapshot(
    bucket: str,
    tour_id: str,
    upload_id: str,
    entries: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]],
) -> None:
    body = {
        "tourId": tour_id,
        "uploadId": upload_id,
        "entries": [
            {
                "key": {"stayDate": item["stayDate"], "riderId": item["riderId"]},
                "previous": previous,
            }
            for item, previous in entries
        ],
    }
    s3_client.put_object(
        Bucket=bucket,
        Key=_hotel_upload_snapshot_key(tour_id, upload_id),
        Body=json.dumps(body, default=_json_number).encode("utf-8"),
        ContentType="application/json",
    )


def _read_hotel_upload_snapshot(
    bucket: str, tour_id: str, upload_id: str
) -> List[Tuple[Dict[str, str], Optional[Dict[str, Any]]]]:
    obj = s3_client.get_object(
        Bucket=bucket, Key=_hotel_upload_snapshot_key(tour_id, upload_id)
    )
    body = json.loads(obj["Body"].read(), parse_float=Decimal)
    return [(entry["key"], entry.get("previous")) for entry in body.get("entries", [])]


def _rollback_hotel_upload(
    tour_id: str,
    upload_id: str,
    entries: List[Tuple[Dict[str, str], Optional[Dict[str, Any]]]],
) -> None:
    """Restore pre-upload items; only touches items still owned by this upload."""
    table = get_tour_table("RoomAllocation", tour_id)
    owned = {
        "ConditionExpression": "uploadId = :uploadId",
        "ExpressionAttributeValues": {":uploadId": upload_id},
    }
    for key, previous in entries:
        try:
            if previous:
                table.put_item(Item=previous, **owned)
            else:
                table.delete_item(Key=key, **owned)
        except ClientError as exc:
            if (
                exc.response.get("Error", {}).get("Code")
                != "ConditionalCheckFailedException"
            ):
                raise
    logger.info(
        "Rolled back %d allocation(s) for hotel upload %s/%s",
        len(entries),
        tour_id,
        upload_id,
    )


def _put_condition(previous: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Optimistic check that the item is unchanged since validation read it."""
    if previous is None:
        return {"ConditionExpression": "attribute_not_exists(riderId)"}
    if previous.get("updatedAt") is None:
        return {
            "ConditionExpression": "attribute_exists(riderId) AND attribute_not_exists(updatedAt)"
        }
    return {
        "ConditionExpression": "updatedAt = :previousUpdatedAt",
        "ExpressionAttributeValues": {":previousUpdatedAt": previous["updatedAt"]},
    }


def _apply_hotel_upload(
    tour_id: str,
    upload_id: str,
    entries: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]],
    check_time,
) -> None:
    table = get_tour_table("RoomAllocation", tour_id)
    committed: List[Tuple[Dict[str, str], Optional[Dict[str, Any]]]] = []
    try:
        for start in range(0, len(entries), TRANSACT_MAX_ITEMS):
            check_time()
            chunk = entries[start : start + TRANSACT_MAX_ITEMS]
            table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": table.name,
                            "Item": item,
                            **_put_condition(previous),
                        }
                    }
                    for item, previous in chunk
                ]
            )
            committed.extend(
                ({"stayDate": item["stayDate"], "riderId": item["riderId"]}, previous)
                for item, previous in chunk
            )
    except ClientError as exc:
        _rollback_hotel_upload(tour_id, upload_id, committed)
        reasons = exc.response.get("CancellationReasons") or []
        if exc.response.get("Error", {}).get(
            "Code"
        ) == "TransactionCanceledException" and any(
            reason.get("Code") == "ConditionalCheckFailed" for reason in reasons
        ):
            raise HotelUploadRejected(
                "CONCURRENT_MODIFICATION",
                f"Room allocations changed while this file was being processed. {NOTHING_CHANGED}; re-upload the file.",
            ) from exc
        raise
    except Exception:
        _rollback_hotel_upload(tour_id, upload_id, committed)
        raise


def process_hotel_upload(
    bucket: Optional[str], key: Optional[str], context: Any = None
) -> Dict[str, Any]:
    """Validate an uploaded hotel allocation CSV in full, then apply it all-or-nothing (D21)."""
    target = _parse_hotel_upload_key(bucket, key)
    if not target:
        logger.warning("Ignoring object outside hotel upload scope: %s/%s", bucket, key)
        return {"status": "IGNORED"}
    tour_id, upload_id, object_key = target

    started = utc_now_iso()
    claimed = _update_upload_status(
        tour_id,
        upload_id,
        {
            "status": HotelUploadStatus.VALIDATING.value,
            "processingStartedAt": started,
            "updatedAt": started,
        },
        HotelUploadStatus.PENDING.value,
    )
    if not claimed:
        logger.info("Hotel upload %s/%s is not PENDING; skipping", tour_id, upload_id)
        return {"status": "IGNORED", "tourId": tour_id, "uploadId": upload_id}

    config = _get_hotel_upload_config()
    max_errors = config["maxStoredErrors"]

    def check_time() -> None:
        _ensure_time_remaining(context, config["timeReserveSeconds"])

    row_count: Optional[int] = None
    try:
        text, errors = _read_hotel_upload_file(
            bucket, object_key, config["maxFileSizeBytes"]
        )
        if errors:
            return _reject_upload(tour_id, upload_id, errors, max_errors)
        check_time()

        directives, columns, rows, errors = _parse_hotel_upload_csv(text)
        row_count = len(rows)
        if not errors and not rows:
            errors = [
                _upload_error(
                    FILE_LEVEL_ROW, "EMPTY_FILE", "The file has no data rows."
                )
            ]
        if not errors and row_count > config["maxDataRows"]:
            errors = [
                _upload_error(
                    FILE_LEVEL_ROW,
                    "TOO_MANY_ROWS",
                    f"The file has {row_count} data rows; the maximum is {config['maxDataRows']}.",
                )
            ]
        if errors:
            return _reject_upload(tour_id, upload_id, errors, max_errors, row_count)

        stay_dates, errors = _resolve_stay_dates(directives, config["maxStayDates"])
        riders = {
            item["riderId"]: item for item in scan_tour_items("TourRider", tour_id)
        }
        hotel_ids = {
            item["hotelId"]
            for item in scan_tour_items("Hotel", tour_id)
            if str(item.get("hotelId", "")).startswith("HTL-")
        }
        records, row_errors = _validate_hotel_upload_rows(
            rows, columns, directives, riders, hotel_ids
        )
        errors.extend(row_errors)
        # Phase 2 only runs on a structurally clean file to avoid misleading cross-row errors.
        if errors:
            return _reject_upload(tour_id, upload_id, errors, max_errors, row_count)
        check_time()

        existing, errors = _validate_hotel_upload_batch(
            tour_id, records, stay_dates, check_time
        )
        if errors:
            return _reject_upload(tour_id, upload_id, errors, max_errors, row_count)
        check_time()

        status_item = (
            get_tour_item("Hotel", tour_id, {"hotelId": f"UPLOAD#{upload_id}"}) or {}
        )
        entries = _build_hotel_upload_items(
            records, stay_dates, existing, upload_id, status_item.get("createdBy")
        )
        _write_hotel_upload_snapshot(bucket, tour_id, upload_id, entries)
        apply_started = utc_now_iso()
        if not _update_upload_status(
            tour_id,
            upload_id,
            {"applyStartedAt": apply_started, "updatedAt": apply_started},
            HotelUploadStatus.VALIDATING.value,
        ):
            logger.warning(
                "Hotel upload %s/%s left VALIDATING before apply; aborting",
                tour_id,
                upload_id,
            )
            return {"status": "IGNORED", "tourId": tour_id, "uploadId": upload_id}

        _apply_hotel_upload(tour_id, upload_id, entries, check_time)
        finished = utc_now_iso()
        _update_upload_status(
            tour_id,
            upload_id,
            {
                "status": HotelUploadStatus.APPLIED.value,
                "rowCount": row_count,
                "errorCount": 0,
                "errors": [],
                "appliedCount": len(entries),
                "processedAt": finished,
                "updatedAt": finished,
            },
            HotelUploadStatus.VALIDATING.value,
        )
        logger.info(
            "Hotel upload %s/%s applied %d allocation(s)",
            tour_id,
            upload_id,
            len(entries),
        )
        return {
            "status": HotelUploadStatus.APPLIED.value,
            "tourId": tour_id,
            "uploadId": upload_id,
        }
    except HotelUploadDeadline:
        logger.warning(
            "Hotel upload %s/%s stopped: time reserve reached", tour_id, upload_id
        )
        error = _upload_error(
            FILE_LEVEL_ROW,
            "PROCESSING_TIMEOUT",
            f"Processing did not finish in time. {NOTHING_CHANGED}; re-upload the file or split it into smaller files.",
        )
        return _reject_upload(tour_id, upload_id, [error], max_errors, row_count)
    except HotelUploadRejected as exc:
        return _reject_upload(
            tour_id,
            upload_id,
            [_upload_error(FILE_LEVEL_ROW, exc.code, exc.message)],
            max_errors,
            row_count,
        )
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("Hotel upload %s/%s failed", tour_id, upload_id)
        error = _upload_error(
            FILE_LEVEL_ROW,
            "PROCESSING_ERROR",
            f"The file could not be processed. {NOTHING_CHANGED}; re-upload the file.",
        )
        return _reject_upload(tour_id, upload_id, [error], max_errors, row_count)


def handle_hotel_upload_failure(event: Dict[str, Any]) -> Dict[str, Any]:
    """OnFailure destination for the processor: records hard timeouts/crashes and rolls back a started apply."""
    detail = (event.get("requestPayload") or {}).get("detail") or {}
    bucket = (detail.get("bucket") or {}).get("name")
    target = _parse_hotel_upload_key(bucket, (detail.get("object") or {}).get("key"))
    if not target:
        logger.warning("Ignoring failure record outside hotel upload scope")
        return {"status": "IGNORED"}
    tour_id, upload_id, _ = target

    status_item = get_tour_item("Hotel", tour_id, {"hotelId": f"UPLOAD#{upload_id}"})
    if (
        not status_item
        or status_item.get("status") != HotelUploadStatus.VALIDATING.value
    ):
        logger.info(
            "Hotel upload %s/%s is not VALIDATING; nothing to recover",
            tour_id,
            upload_id,
        )
        return {"status": "IGNORED", "tourId": tour_id, "uploadId": upload_id}

    response_payload = event.get("responsePayload") or {}
    error_type = str(response_payload.get("errorType", ""))
    error_message = str(response_payload.get("errorMessage", ""))
    logger.error(
        "Hotel upload %s/%s processor failed: %s %s",
        tour_id,
        upload_id,
        error_type,
        error_message,
    )
    timed_out = error_type == "Sandbox.Timedout" or "timed out" in error_message.lower()

    rolled_back = True
    if status_item.get("applyStartedAt"):
        try:
            _rollback_hotel_upload(
                tour_id,
                upload_id,
                _read_hotel_upload_snapshot(bucket, tour_id, upload_id),
            )
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception(
                "Rollback failed for hotel upload %s/%s", tour_id, upload_id
            )
            rolled_back = False

    if not rolled_back:
        error = _upload_error(
            FILE_LEVEL_ROW,
            "PROCESSING_ERROR",
            "Processing failed and some allocations may not have been restored. Contact an administrator before re-uploading.",
        )
    elif timed_out:
        error = _upload_error(
            FILE_LEVEL_ROW,
            "PROCESSING_TIMEOUT",
            f"Processing did not finish in time. {NOTHING_CHANGED}; re-upload the file or split it into smaller files.",
        )
    else:
        error = _upload_error(
            FILE_LEVEL_ROW,
            "PROCESSING_ERROR",
            f"The file could not be processed. {NOTHING_CHANGED}; re-upload the file.",
        )
    return _reject_upload(
        tour_id, upload_id, [error], HOTEL_UPLOAD_CONFIG_DEFAULTS["maxStoredErrors"]
    )


def _validate_user_role(role: str) -> None:
    valid_roles = [member.value for member in UserRole]
    if role not in valid_roles and not re.fullmatch(r"PS_\d+_USER", role or ""):
        raise ValidationError(
            f"Invalid role. Must be one of: {', '.join(valid_roles)} or PS_<n>_USER",
            {"field": "role", "value": role},
        )


def _get_managed_cognito_user(user_id: str) -> Optional[Dict[str, Any]]:
    """Look up a managed Cognito user by sub. Fails closed: raises if the pool
    is not configured or the lookup itself fails, rather than assuming validity."""
    user_pool_id = os.environ.get("MGMT_USER_POOL_ID")
    if not user_pool_id:
        raise RuntimeError("MGMT_USER_POOL_ID is not configured")
    response = cognito_client.list_users(
        UserPoolId=user_pool_id,
        Filter=f'sub = "{user_id}"',
        Limit=1,
    )
    users = response.get("Users", [])
    return users[0] if users else None


def _validate_event_assignments(tour_id: str, event_assignments: Any) -> None:
    if event_assignments is None:
        return
    if not isinstance(event_assignments, list):
        raise ValidationError(
            "eventAssignments must be a list", {"field": "eventAssignments"}
        )
    for assignment in event_assignments:
        if not isinstance(assignment, dict):
            raise ValidationError(
                "eventAssignments entries must be objects",
                {"field": "eventAssignments"},
            )
        validate_event_id(assignment.get("eventId"))
        if not _get_event_definition(tour_id, assignment.get("eventId")):
            raise ValidationError(
                "One or more eventAssignments reference an event that does not exist.",
                {"field": "eventAssignments", "value": assignment.get("eventId")},
            )
        dates = assignment.get("dates")
        if dates != "ALL":
            if not isinstance(dates, list):
                raise ValidationError(
                    "eventAssignments.dates must be a list or ALL",
                    {"field": "eventAssignments"},
                )
            for date in dates:
                validate_iso_date(date, "dates")


def create_tour_user(event: Dict[str, Any]) -> Dict[str, Any]:
    tour_id = (event.get("pathParameters") or {}).get("tourId")
    body, err = parse_body(event)
    if err:
        return err
    try:
        validate_required_fields(body, ["userId", "role"])
        validate_cognito_user_id(body["userId"])
        _validate_user_role(body["role"])
        _validate_event_assignments(tour_id, body.get("eventAssignments"))
        if body.get("hotelId"):
            validate_hotel_id(body["hotelId"])
            if not get_tour_item("Hotel", tour_id, {"hotelId": body["hotelId"]}):
                raise ValidationError(
                    "hotelId references a hotel that does not exist.",
                    {"field": "hotelId", "value": body["hotelId"]},
                )
    except ValidationError as exc:
        code = (
            "INVALID_EVENT_ASSIGNMENT"
            if exc.details.get("field") == "eventAssignments"
            else "VALIDATION_ERROR"
        )
        return error_response(code, exc.message, status_code=400, details=exc.details)

    try:
        cognito_user = _get_managed_cognito_user(body["userId"])
    except (RuntimeError, ClientError):
        return internal_error_response("Unable to verify managed user")
    if not cognito_user:
        return error_response(
            "USER_NOT_FOUND", "Managed user not found.", status_code=404
        )

    # username/email/name are snapshotted from Cognito at assignment time (not
    # trusted from the request body), so the tour-scoped record stays accurate
    # even if the Cognito user pool is later modified or deleted.
    cognito_attrs = {
        attr.get("Name"): attr.get("Value")
        for attr in cognito_user.get("Attributes", [])
    }

    now = utc_now_iso()
    item = {
        "userId": body["userId"],
        "username": cognito_user.get("Username"),
        "email": cognito_attrs.get("email"),
        "name": cognito_attrs.get("name"),
        "role": body["role"],
        "status": body.get("status", "ACTIVE"),
        "assignedStage": body.get("assignedStage"),
        "hotelId": body.get("hotelId"),
        "eventAssignments": body.get("eventAssignments"),
        "assignedActivityIds": body.get("assignedActivityIds"),
        "createdAt": now,
        "createdBy": get_claim(event, "sub"),
        "updatedAt": now,
        "updatedBy": get_claim(event, "sub"),
    }
    try:
        put_tour_item(
            "User", tour_id, item, condition_expression="attribute_not_exists(userId)"
        )
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        ):
            return error_response(
                "USER_ALREADY_EXISTS",
                "A user with this ID already exists.",
                status_code=409,
            )
        return internal_error_response("Failed to create tour user")
    return success_response(item, status_code=201)


def update_tour_user(event: Dict[str, Any]) -> Dict[str, Any]:
    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    user_id = params.get("userId")
    body, err = parse_body(event)
    if err:
        return err
    item = get_tour_item("User", tour_id, {"userId": user_id})
    if not item:
        return error_response(
            "USER_NOT_FOUND", "Managed user not found.", status_code=404
        )
    try:
        if "role" in body:
            _validate_user_role(body["role"])
        if "eventAssignments" in body:
            _validate_event_assignments(tour_id, body.get("eventAssignments"))
        if "hotelId" in body and body.get("hotelId") is not None:
            validate_hotel_id(body["hotelId"])
            if not get_tour_item("Hotel", tour_id, {"hotelId": body["hotelId"]}):
                raise ValidationError(
                    "hotelId references a hotel that does not exist.",
                    {"field": "hotelId", "value": body["hotelId"]},
                )
    except ValidationError as exc:
        code = (
            "INVALID_EVENT_ASSIGNMENT"
            if exc.details.get("field") == "eventAssignments"
            else "VALIDATION_ERROR"
        )
        return error_response(code, exc.message, status_code=400, details=exc.details)

    for field in (
        "username",
        "email",
        "name",
        "role",
        "status",
        "assignedStage",
        "hotelId",
        "eventAssignments",
        "assignedActivityIds",
    ):
        if field in body:
            if body[field] is None:
                item.pop(field, None)
            else:
                item[field] = body[field]
    item["updatedAt"] = utc_now_iso()
    item["updatedBy"] = get_claim(event, "sub")
    put_tour_item(
        "User", tour_id, item, condition_expression="attribute_exists(userId)"
    )
    return success_response(item)


def get_current_tour_user(event: Dict[str, Any]) -> Dict[str, Any]:
    """Return the caller's own tour-scoped User-{tourId} record, keyed by their Cognito sub."""
    tour_id = (event.get("pathParameters") or {}).get("tourId")
    if not tour_id:
        return bad_request_response("tourId is required in path")
    try:
        validate_tour_id(tour_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)

    user_id = get_claim(event, "sub")
    if not user_id:
        return error_response("FORBIDDEN", "User identity missing.", status_code=403)

    item = get_tour_item("User", tour_id, {"userId": user_id})
    if not item:
        return error_response(
            "USER_NOT_FOUND", "You are not assigned to this tour.", status_code=404
        )
    return success_response(item)
