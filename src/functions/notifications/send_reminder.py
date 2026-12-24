import sys

from notification_common import get_jwt_claim, parse_json_body
import applicant_service
import event_effects
import event_schedule
from dynamodb_utils import get_item, get_tour_item, query_tour_items, scan_tour_items
from logger import get_logger, log_event
from models import EventRecordOutcome, TourRiderStatus, is_cancelled_checkin_item
from notification_service import notify
from rbac import Permission, require_permission
from response import bad_request_response, error_response, success_response
from handler_utils import api_handler

sys.path.insert(0, "/opt/python")

logger = get_logger(__name__)

RIDE_REMINDER = "RIDE_CHECKIN_NOT_STARTED"
EVENT_REMINDER = "EVENT_CHECKIN_NOT_STARTED"
APPLICANT_REMINDER = "APPLICANT_ACTIVITY"
APPLICANT_RULES = {"APPLICANT_ACTIVITY_OPEN", "APPLICANT_ACTIVITY_REMINDER"}
MAX_APPLICANT_RECIPIENTS = 1000


def _eligible_rider_ids(tour_id):
    rows = scan_tour_items("TourRider", tour_id)
    eligible = []
    for row in rows:
        if row.get("status") in {
            TourRiderStatus.REGISTERED.value,
            TourRiderStatus.ACTIVE.value,
        }:
            rider_id = row.get("riderId")
            if rider_id:
                eligible.append(rider_id)
    return eligible


def _ride_not_started_riders(tour_id, ride_id):
    checkins = query_tour_items(
        table_type="CheckIn",
        tour_id=tour_id,
        key_condition_expression="rideId = :rid",
        expression_values={":rid": ride_id},
    )
    started = set()
    for row in checkins:
        if is_cancelled_checkin_item(row):
            continue
        if bool(row.get("isNotRiding")) or bool(row.get("isQuitRiding")):
            continue
        if row.get("stageNumber") == 0:
            rider_id = row.get("riderId")
            if rider_id:
                started.add(rider_id)
    return [
        rider_id for rider_id in _eligible_rider_ids(tour_id) if rider_id not in started
    ]


def _event_not_started_riders(tour_id, event_id, occurrence_id):
    event_definition = get_tour_item("Event", tour_id, {"eventId": event_id})
    if not event_definition:
        raise ValueError("Event not found")
    notification_cfg = event_definition.get("notificationConfig") or {}
    if not notification_cfg.get("reminderEnabled"):
        raise RuntimeError("Event definition does not allow reminders for this event")

    records = scan_tour_items("EventActivityLogs", tour_id)
    started = {
        row.get("riderId")
        for row in records
        if row.get("occurrenceId") == occurrence_id
        and not row.get("cancelledAt")
        and row.get("outcome") != EventRecordOutcome.PAYMENT_PENDING.value
        and row.get("riderId")
    }
    return (
        [
            rider_id
            for rider_id in _eligible_rider_ids(tour_id)
            if rider_id not in started
        ],
        notification_cfg.get("reminderRuleId"),
    )


def _applicant_activity_recipients(
    tour_id, event_id, occurrence_id, activity_id, rule_id
):
    """Profiles of applicants eligible for the activity (and not yet recorded for
    ``APPLICANT_ACTIVITY_REMINDER``), plus the shared message context.

    Raises LookupError(code) when the event, occurrence or activity is missing.
    """
    event_definition = get_tour_item("Event", tour_id, {"eventId": event_id})
    if not event_definition or not event_effects.is_applicant_event(event_definition):
        raise LookupError("EVENT_NOT_FOUND")
    if not occurrence_id.startswith(f"{event_id}#"):
        raise LookupError("OCCURRENCE_NOT_FOUND")
    occurrence = get_tour_item(
        "EventOccurrence",
        tour_id,
        {"eventId": event_id, "dateSeq": occurrence_id.split("#", 1)[1]},
    )
    if not occurrence:
        raise LookupError("OCCURRENCE_NOT_FOUND")
    activity = next(
        (
            item
            for item in event_definition.get("activities") or []
            if item.get("activityId") == activity_id
        ),
        None,
    )
    if not activity:
        raise LookupError("ACTIVITY_NOT_FOUND")

    eligible = applicant_service.eligible_statuses(activity)
    applicants = [
        item
        for item in applicant_service.all_applicants(tour_id)
        if item.get("status") in eligible and item.get("profileId")
    ]
    if rule_id == "APPLICANT_ACTIVITY_REMINDER":
        recorded = {
            row.get("riderId")
            for row in query_tour_items(
                "EventActivityLogs",
                tour_id,
                key_condition_expression="occurrenceId = :occurrenceId",
                expression_values={":occurrenceId": occurrence_id},
            )
            if row.get("activityId") == activity_id
            and not row.get("cancelledAt")
            and row.get("outcome") != EventRecordOutcome.PAYMENT_PENDING.value
        }
        applicants = [
            item for item in applicants if item.get("preRegistrationId") not in recorded
        ]
    applicants.sort(
        key=lambda item: applicant_service.participant_number(
            item.get("preRegistrationId")
        )
    )
    tour = get_item("TOUR_MASTER_TABLE", {"tourId": tour_id}) or {}
    opens_on, closes_on = event_schedule.activity_window(occurrence, activity)
    context_payload = {
        "tourId": tour_id,
        "tourName": tour.get("name") or tour_id,
        "eventId": event_id,
        "occurrenceId": occurrence_id,
        "activityId": activity_id,
        "activityName": activity.get("name") or activity_id,
        "opensOn": opens_on,
        "closesOn": closes_on,
    }
    return [item["profileId"] for item in applicants], context_payload


def _send_applicant_reminder(body, tour_id, actor):
    event_id = body.get("eventId")
    occurrence_id = body.get("occurrenceId")
    activity_id = body.get("activityId")
    rule_id = body.get("ruleId")
    for field_name, value in (
        ("eventId", event_id),
        ("occurrenceId", occurrence_id),
        ("activityId", activity_id),
    ):
        if not isinstance(value, str) or not value:
            return bad_request_response(
                f"{field_name} is required for {APPLICANT_REMINDER}"
            )
    if rule_id not in APPLICANT_RULES:
        return bad_request_response(
            f"ruleId must be one of: {', '.join(sorted(APPLICANT_RULES))}"
        )
    try:
        profile_ids, context_payload = _applicant_activity_recipients(
            tour_id, event_id, occurrence_id, activity_id, rule_id
        )
    except LookupError as exc:
        code = str(exc.args[0])
        return error_response(code, "Not found.", status_code=404)

    truncated = len(profile_ids) > MAX_APPLICANT_RECIPIENTS
    profile_ids = profile_ids[:MAX_APPLICANT_RECIPIENTS]
    if not profile_ids:
        return success_response({"notificationId": None, "targetCount": 0})
    notification_id = notify(
        rule_id=rule_id,
        tour_id=tour_id,
        context=context_payload,
        audience_override=[f"PROFILE#{profile_id}" for profile_id in profile_ids],
        actor=actor,
    )
    return success_response(
        {
            "notificationId": notification_id,
            "targetCount": len(profile_ids),
            "truncated": truncated,
        }
    )


@api_handler("Failed to send reminder")
def lambda_handler(event, context):
    try:
        log_event(logger, event)
        deny = require_permission(event, Permission.NOTIFICATION_MANAGE)
        if deny:
            return deny

        body = parse_json_body(event)
        reminder_type = body.get("reminderType")
        tour_id = body.get("tourId")
        if reminder_type not in {RIDE_REMINDER, EVENT_REMINDER, APPLICANT_REMINDER}:
            return bad_request_response(
                f"reminderType must be one of: {RIDE_REMINDER}, {EVENT_REMINDER}, "
                f"{APPLICANT_REMINDER}"
            )
        if not isinstance(tour_id, str) or not tour_id:
            return bad_request_response("tourId is required")

        actor = get_jwt_claim(event, "sub", "system")
        reminder_rule_id = body.get("ruleId")
        if reminder_type == APPLICANT_REMINDER:
            return _send_applicant_reminder(body, tour_id, actor)

        if reminder_type == RIDE_REMINDER:
            ride_id = body.get("rideId")
            if not isinstance(ride_id, str) or not ride_id:
                return bad_request_response(
                    "rideId is required for RIDE_CHECKIN_NOT_STARTED"
                )
            target_riders = _ride_not_started_riders(tour_id, ride_id)
            rule_id = reminder_rule_id or "RIDE_CHECKIN_REMINDER"
            context_payload = {"tourId": tour_id, "rideId": ride_id}
        else:
            event_id = body.get("eventId")
            occurrence_id = body.get("occurrenceId")
            if not isinstance(event_id, str) or not event_id:
                return bad_request_response(
                    "eventId is required for EVENT_CHECKIN_NOT_STARTED"
                )
            if not isinstance(occurrence_id, str) or not occurrence_id:
                return bad_request_response(
                    "occurrenceId is required for EVENT_CHECKIN_NOT_STARTED"
                )
            try:
                target_riders, configured_rule = _event_not_started_riders(
                    tour_id, event_id, occurrence_id
                )
            except ValueError:
                return error_response(
                    "EVENT_NOT_FOUND", "Event not found.", status_code=404
                )
            except RuntimeError as exc:
                return error_response("REMINDER_NOT_ALLOWED", str(exc), status_code=409)
            rule_id = reminder_rule_id or configured_rule or "EVENT_CHECKIN_REMINDER"
            context_payload = {
                "tourId": tour_id,
                "eventId": event_id,
                "occurrenceId": occurrence_id,
            }

        if not target_riders:
            return success_response({"notificationId": None, "targetCount": 0})

        audiences = [f"TOUR#{tour_id}#RIDER#{rider_id}" for rider_id in target_riders]
        notification_id = notify(
            rule_id=rule_id,
            tour_id=tour_id,
            context=context_payload,
            audience_override=audiences,
            actor=actor,
        )
        return success_response(
            {
                "notificationId": notification_id,
                "targetCount": len(target_riders),
                "riderIds": target_riders,
            }
        )
    except ValueError as exc:
        return bad_request_response(str(exc))
