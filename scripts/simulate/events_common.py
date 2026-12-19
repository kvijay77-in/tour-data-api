"""Event Engine builders shared by the event and tour registration scenarios."""

from datetime import date, datetime, timedelta, timezone

from boto3.dynamodb.conditions import Key

from sim_common import (
    delete_items,
    get_table,
    logger,
    query_all_items,
)

# ============================================================================
# EVENT ENGINE SIMULATION (generic — event/activity/occurrence content is
# entirely scenario-config driven; nothing about a specific event is
# hardcoded here, only generic defaults for optional config fields)
# ============================================================================

EVENT_OCCURRENCE_STATUS_PLANNED = "PLANNED"
EVENT_OCCURRENCE_STATUS_ACTIVE = "ACTIVE"
EVENT_OCCURRENCE_STATUS_COMPLETED = "COMPLETED"
# Optional activity fields (Event Engine effects, inputs and windows).
ACTIVITY_EXTENSION_KEYS = {
    "effect": "effect",
    "decision_options": "decisionOptions",
    "eligible_statuses": "eligibleStatuses",
    "input_fields": "inputFields",
    "notify_on_record_rule_id": "notifyOnRecordRuleId",
}
ACTIVITY_CONFIG_DEFAULTS = {
    "enabled": True,
    "mandatory": False,
    "allowed_type_codes": [],
    "allow_opt_out": False,
    "prerequisite_activity_ids": [],
    "restrict_to_assigned_users": True,
    "variant_options": [],
    "notes": "",
}


def resolve_anchor_date(config):
    """Resolve the event scenario's 'today' anchor date, used as day_offset=0."""
    anchor_cfg = (config.get("date_strategy") or {}).get("anchor_date", "today")
    if isinstance(anchor_cfg, str) and anchor_cfg.strip().lower() == "today":
        return date.today()
    return date.fromisoformat(str(anchor_cfg))


def _payment_block(payment_cfg):
    """Scenario ``payment`` -> the activity's ``payment`` block (enabled by default)."""
    keys = {
        "amount_paise": "amountPaise",
        "on_success_status": "onSuccessStatus",
    }
    block = {keys.get(key, key): value for key, value in payment_cfg.items()}
    return {"enabled": True, **block}


def build_activity_item(activity_cfg, context):
    """Convert one scenario-config activity entry into an Event.activities[] item."""
    merged = {**ACTIVITY_CONFIG_DEFAULTS, **activity_cfg}
    item = {
        "activityId": merged["activity_id"],
        "name": merged["name"],
        "sequenceNo": int(merged["sequence_no"]),
        "enabled": bool(merged["enabled"]),
        "mandatory": bool(merged["mandatory"]),
        "allowedTypeCodes": list(merged["allowed_type_codes"]),
        "allowOptOut": bool(merged["allow_opt_out"]),
        "prerequisiteActivityIds": list(merged["prerequisite_activity_ids"]),
        "restrictToAssignedUsers": bool(merged["restrict_to_assigned_users"]),
        "variantOptions": list(merged["variant_options"]),
        "notes": merged["notes"],
    }
    if "self_service_allowed" in activity_cfg:
        item["selfServiceAllowed"] = activity_cfg["self_service_allowed"]
    if activity_cfg.get("payment") is not None:
        item["payment"] = _payment_block(activity_cfg["payment"])
    for config_key, item_key in ACTIVITY_EXTENSION_KEYS.items():
        if activity_cfg.get(config_key) is not None:
            item[item_key] = activity_cfg[config_key]
    anchor_date = (
        (context or {}).get("anchor_date") if isinstance(context, dict) else None
    )
    if anchor_date is not None:
        for config_key, item_key in (
            ("opens_offset_days", "opensOn"),
            ("closes_offset_days", "closesOn"),
        ):
            if activity_cfg.get(config_key) is not None:
                item[item_key] = (
                    anchor_date + timedelta(days=int(activity_cfg[config_key]))
                ).isoformat()
    return item


def resolve_event_window(event_cfg, anchor_date):
    """Event startDate/endDate: explicit ``window`` offsets, else the occurrence span."""
    window = event_cfg.get("window") or {}
    if "start_offset_days" in window and "end_offset_days" in window:
        start_offset = int(window["start_offset_days"])
        end_offset = int(window["end_offset_days"])
    else:
        occurrences = event_cfg.get("occurrences") or [{"day_offset": 0}]
        start_offset = min(int(item.get("day_offset", 0)) for item in occurrences)
        end_offset = max(
            int(item.get("end_day_offset", item.get("day_offset", 0)))
            for item in occurrences
        )
    return (
        (anchor_date + timedelta(days=start_offset)).isoformat(),
        (anchor_date + timedelta(days=end_offset)).isoformat(),
    )


def build_event_definition_item(event_cfg, event_index, anchor_date=None):
    """Convert one scenario-config event entry into an Event-{tourId} item."""
    context = f"events[{event_index}]"
    anchor_date = anchor_date or date.today()
    activities = [
        build_activity_item(
            activity_cfg,
            {"path": f"{context}.activities[{idx}]", "anchor_date": anchor_date},
        )
        for idx, activity_cfg in enumerate(event_cfg["activities"], 1)
    ]
    start_date, end_date = resolve_event_window(event_cfg, anchor_date)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "eventId": event_cfg["event_id"],
        "eventName": event_cfg["event_name"],
        "eventType": event_cfg["event_type"],
        "location": event_cfg["location"],
        "sequenceEnforced": bool(event_cfg["sequence_enforced"]),
        "defaultAllowedTypeCodes": list(event_cfg["default_allowed_type_codes"]),
        "registrationEnabled": bool(event_cfg.get("registration_enabled", False)),
        "selfServiceAllowed": bool(event_cfg.get("self_service_allowed", False)),
        "participantScope": event_cfg.get("participant_scope", "TOUR_RIDER"),
        "startDate": start_date,
        "endDate": end_date,
        "activities": activities,
        "createdAt": now,
        "updatedAt": now,
        "updatedBy": "simulation-script",
    }


def build_occurrence_item(event_id, occurrence_cfg, anchor_date, seed_in_progress):
    """
    Convert one scenario-config occurrence entry into an EventOccurrence item.

    Status/timing is derived generically from day_offset relative to the
    anchor ("today") date:
      - day_offset < 0  -> COMPLETED (fully in the past)
      - day_offset == 0 -> PLANNED by default ("start of event", fresh for
        manual testing), or the configured in_progress status when
        seed_in_progress is requested and the occurrence has an
        'in_progress' block
      - day_offset > 0  -> PLANNED (future, untouched)

    Returns (item, meta) where meta carries day_offset/seq/linked_event_id
    for the second-pass linked-occurrence resolution and record generation.
    """
    day_offset = int(occurrence_cfg["day_offset"])
    seq = int(occurrence_cfg["seq"])
    occurrence_date = (anchor_date + timedelta(days=day_offset)).isoformat()
    end_date = (
        anchor_date
        + timedelta(days=int(occurrence_cfg.get("end_day_offset", day_offset)))
    ).isoformat()
    date_seq = f"{occurrence_date}#{seq}"
    occurrence_id = f"{event_id}#{date_seq}"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    status = EVENT_OCCURRENCE_STATUS_PLANNED
    started_at = None
    completed_at = None

    if day_offset < 0:
        status = EVENT_OCCURRENCE_STATUS_COMPLETED
        started_at = f"{occurrence_date}T06:00:00Z"
        completed_at = f"{occurrence_date}T20:00:00Z"
    elif day_offset == 0 and seed_in_progress and occurrence_cfg.get("in_progress"):
        status = occurrence_cfg["in_progress"].get(
            "status", EVENT_OCCURRENCE_STATUS_ACTIVE
        )
        started_at = f"{occurrence_date}T06:00:00Z"

    item = {
        "eventId": event_id,
        "dateSeq": date_seq,
        "occurrenceId": occurrence_id,
        "date": occurrence_date,
        "startDate": occurrence_date,
        "endDate": end_date,
        "seq": seq,
        "status": status,
        "activityOverrides": [],
        "restrictToAssignedUsers": bool(
            occurrence_cfg.get("restrict_to_assigned_users", True)
        ),
        "startedAt": started_at,
        "completedAt": completed_at,
        "createdAt": now,
        "updatedAt": now,
        "updatedBy": "simulation-script",
    }
    if "self_service_allowed" in occurrence_cfg:
        item["selfServiceAllowed"] = occurrence_cfg["self_service_allowed"]
    item = {k: v for k, v in item.items() if v is not None}

    meta = {
        "day_offset": day_offset,
        "seq": seq,
        "linked_event_id": occurrence_cfg.get("linked_event_id"),
    }
    return item, meta


def clean_event_data(dynamodb, stack_name, tour_id, event_ids):
    """Delete existing data (definition, occurrences, activity logs, registrations) for the given events only."""
    event_table = get_table(dynamodb, stack_name, "Event", tour_id=tour_id)
    occurrence_table = get_table(
        dynamodb, stack_name, "EventOccurrence", tour_id=tour_id
    )
    logs_table = get_table(dynamodb, stack_name, "EventActivityLogs", tour_id=tour_id)
    registration_table = get_table(
        dynamodb, stack_name, "EventRegistration", tour_id=tour_id
    )

    for event_id in event_ids:
        occurrences = query_all_items(
            occurrence_table,
            Key("eventId").eq(event_id),
            projection_expression="eventId, dateSeq, occurrenceId",
        )
        log_count = 0
        registration_count = 0
        for occurrence in occurrences:
            occurrence_id = occurrence["occurrenceId"]
            logs = query_all_items(
                logs_table,
                Key("occurrenceId").eq(occurrence_id),
                projection_expression="occurrenceId, recordId",
            )
            log_count += delete_items(logs_table, logs)
            registrations = query_all_items(
                registration_table,
                Key("occurrenceId").eq(occurrence_id),
                projection_expression="occurrenceId, riderId",
            )
            registration_count += delete_items(registration_table, registrations)

        delete_items(
            occurrence_table,
            [{"eventId": o["eventId"], "dateSeq": o["dateSeq"]} for o in occurrences],
        )
        event_table.delete_item(Key={"eventId": event_id})
        logger.info(
            "  Cleaned event %s: %s occurrence(s), %s activity record(s), %s registration(s)",
            event_id,
            len(occurrences),
            log_count,
            registration_count,
        )
