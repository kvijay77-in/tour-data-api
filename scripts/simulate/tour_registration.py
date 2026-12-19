"""``tour_registration_generation``: applicants in every registration status."""

import json
import os
import random
import sys
from datetime import date, datetime, timedelta, timezone

from boto3.dynamodb.conditions import Key

from sim_common import (
    SCENARIO_TYPE_TOUR_REGISTRATION,
    build_table_name,
    create_dynamodb_session,
    delete_items,
    fetch_rider_profiles,
    fetch_tour,
    format_sequence_id,
    get_scenario_metadata,
    get_scenario_type,
    get_table,
    load_to_dynamodb,
    logger,
    parse_sequence_number,
    print_run_header,
    require_list,
    require_mapping,
    scan_table_items,
    validate_allowed_value,
    validate_scenario_contract,
    write_json,
)
from events_common import (
    build_activity_item,
    build_event_definition_item,
    build_occurrence_item,
    clean_event_data,
    resolve_anchor_date,
)

# ============================================================================
# TOUR REGISTRATION (APPLICANT) SCENARIO
# ============================================================================

APPLICANT_STATUS_ORDER = (
    "PRE_REGISTERED",
    "WAIT_LISTED",
    "NOT_ACCEPTED",
    "CONFIRMED",
    "TOUR_FEE_PAID",
    "REGISTERED",
    "WITHDRAWN",
)
# Status path (after CREATE_PARTICIPANT) used to reach each target status.
APPLICANT_STATUS_PATHS = {
    "PRE_REGISTERED": [],
    "WAIT_LISTED": ["WAIT_LISTED"],
    "NOT_ACCEPTED": ["NOT_ACCEPTED"],
    "CONFIRMED": ["CONFIRMED"],
    "TOUR_FEE_PAID": ["CONFIRMED", "TOUR_FEE_PAID"],
    "REGISTERED": ["CONFIRMED", "TOUR_FEE_PAID", "REGISTERED"],
    "WITHDRAWN": ["WITHDRAWN"],
}
APPLICANT_MILESTONES = {
    "CONFIRMED": "confirmedAt",
    "TOUR_FEE_PAID": "tourFeePaidAt",
    "REGISTERED": "registeredAt",
    "WITHDRAWN": "withdrawnAt",
}
RIDER_TOURS_MILESTONES = {
    "appliedAt": "appliedOn",
    "confirmedAt": "confirmedOn",
    "tourFeePaidAt": "tourFeePaidOn",
    "registeredAt": "registeredOn",
    "withdrawnAt": "withdrawnOn",
}
BUILT_IN_ID_SEQUENCE = {
    "PRE_REGISTRATION": {"prefix": "P", "startAt": 1, "maxValue": 999, "padLength": 0},
    "RIDER": {"prefix": "R", "startAt": 1, "maxValue": 999, "padLength": 0},
}
SIMULATION_ACTOR = "simulation-script"


def resolve_id_sequence(default_cfg, tour_override):
    """Merge a tour override over the default ID sequence config."""
    resolved = {
        kind: dict(cfg) for kind, cfg in (default_cfg or BUILT_IN_ID_SEQUENCE).items()
    }
    for kind, cfg in (tour_override or {}).items():
        resolved[kind] = {**BUILT_IN_ID_SEQUENCE[kind], **cfg}
    for cfg in resolved.values():
        for key in ("startAt", "maxValue", "padLength"):
            cfg[key] = int(cfg[key])
    if resolved["PRE_REGISTRATION"]["prefix"] == resolved["RIDER"]["prefix"]:
        raise ValueError(
            "id_sequence prefixes for PRE_REGISTRATION and RIDER must differ"
        )
    return resolved


def validate_tour_registration_scenario(config):
    """Validate the tour registration scenario structure."""
    validate_scenario_contract(config)
    if get_scenario_type(config) != SCENARIO_TYPE_TOUR_REGISTRATION:
        raise ValueError(f"scenario.type must be '{SCENARIO_TYPE_TOUR_REGISTRATION}'")
    tour_cfg = require_mapping(config, "tour", "config")
    if not tour_cfg.get("tour_id"):
        raise ValueError("tour.tour_id is required")
    event_cfg = require_mapping(config, "event", "config")
    for field_name in ("event_id", "event_name", "location", "window", "occurrence"):
        if field_name not in event_cfg:
            raise ValueError(f"event.{field_name} is required")
    activities = require_list(event_cfg, "activities", "event")
    effects = [item.get("effect") for item in activities]
    for required_effect in ("CREATE_PARTICIPANT", "SET_STATUS", "ALLOCATE_RIDER_ID"):
        if required_effect not in effects:
            raise ValueError(f"event.activities needs a {required_effect} activity")
    if effects.count("CREATE_PARTICIPANT") != 1:
        raise ValueError(
            "event.activities needs exactly one CREATE_PARTICIPANT activity"
        )
    state = event_cfg["occurrence"].get("state", "ACTIVE")
    validate_allowed_value(state, {"ACTIVE", "PLANNED"}, "event.occurrence.state")

    applicants_cfg = require_mapping(config, "applicants", "config")
    status_mix = require_mapping(applicants_cfg, "status_mix", "applicants")
    unknown = sorted(set(status_mix) - set(APPLICANT_STATUS_ORDER))
    if unknown:
        raise ValueError(f"applicants.status_mix has unknown status(es): {unknown}")
    if any(int(count) < 0 for count in status_mix.values()):
        raise ValueError("applicants.status_mix counts must not be negative")
    if sum(int(count) for count in status_mix.values()) <= 0:
        raise ValueError("applicants.status_mix must add up to at least 1")
    roommates = applicants_cfg.get("roommates") or {}
    paid = int(status_mix.get("TOUR_FEE_PAID", 0)) + int(
        status_mix.get("REGISTERED", 0)
    )
    needed = 2 * int(roommates.get("mutual_pairs", 0)) + int(
        roommates.get("one_way", 0)
    )
    if needed > paid:
        raise ValueError(
            f"applicants.roommates needs {needed} fee-paid applicants; status_mix has {paid}"
        )
    resolve_id_sequence(None, config.get("id_sequence"))
    built = [
        build_activity_item(item, {"anchor_date": date.today()}) for item in activities
    ]
    if (
        config.get("payments") is not None
        or applicants_cfg.get("addons")
        or any(item.get("payment") for item in built)
    ):
        _payments_module().validate_payments(config, built)


def _payments_module():
    """The payment part, imported on demand: it loads the payment layers and boto3."""
    import tour_payments  # pylint: disable=import-outside-toplevel

    return tour_payments


def _activity_with_effect(activities, effect, predicate=None):
    for activity in activities:
        if activity.get("effect") == effect and (
            predicate is None or predicate(activity)
        ):
            return activity
    return None


def _input_activity(activities, field_type):
    """The CAPTURE_INPUT activity holding an input field of ``field_type``."""
    for activity in activities:
        for field in activity.get("inputFields") or []:
            if (
                activity.get("effect") == "CAPTURE_INPUT"
                and field.get("type") == field_type
            ):
                return activity, field
    return None, None


def _payment_for(activities, current, target):
    """The payment activity whose success moves current -> target, if any."""
    for activity in activities:
        payment = activity.get("payment") or {}
        eligible = activity.get("eligibleStatuses") or []
        if (
            payment.get("enabled")
            and payment.get("onSuccessStatus") == target
            and (not eligible or current in eligible)
        ):
            return activity
    return None


def _decision_for(activities, current, target):
    """(activity, decision value) of the SET_STATUS option moving current -> target."""
    for activity in activities:
        if activity.get("effect") != "SET_STATUS":
            continue
        eligible = activity.get("eligibleStatuses") or []
        if eligible and current not in eligible:
            continue
        for option in activity.get("decisionOptions") or []:
            if option.get("targetStatus") == target:
                return activity, option["value"]
    raise ValueError(f"No SET_STATUS decision moves {current} to {target}")


def _sim_record(occurrence, activity, participant_id, timestamp, **fields):
    record = {
        "occurrenceId": occurrence["occurrenceId"],
        "recordId": f"{participant_id}#{activity['activityId']}#{timestamp}",
        "eventId": occurrence["eventId"],
        "activityId": activity["activityId"],
        "activityName": activity.get("name"),
        "riderId": participant_id,
        "scannedBy": SIMULATION_ACTOR,
        "timestamp": timestamp,
        "method": "MANUAL",
        "outcome": "COMPLETED",
        "syncedAt": timestamp,
        "isFlagged": False,
        "participantType": "APPLICANT",
        "createdAt": timestamp,
    }
    record.update({key: value for key, value in fields.items() if value is not None})
    return record


def _set_applicant_status(applicant, status, timestamp, context):
    applicant["prevStatus"] = applicant.get("status")
    applicant["status"] = status
    applicant["statusUpdatedAt"] = timestamp
    applicant["statusUpdatedBy"] = SIMULATION_ACTOR
    entry = {"status": status, "at": timestamp, "by": SIMULATION_ACTOR}
    entry.update({key: value for key, value in context.items() if value})
    applicant["statusHistory"].append(entry)
    milestone = APPLICANT_MILESTONES.get(status)
    if milestone and not applicant.get(milestone):
        applicant[milestone] = timestamp
    applicant["updatedAt"] = timestamp


def build_tour_registration_data(
    config, profiles, existing_rider_ids, id_config, anchor_date, rng
):
    """Build every item of a tour registration scenario (pure; no AWS calls).

    ``profiles`` are candidate RiderProfile items not yet in the tour;
    ``existing_rider_ids`` are Rider IDs already in TourRider.
    """
    tour_id = config["tour"]["tour_id"]
    event_cfg = dict(config["event"])
    occurrence_cfg = event_cfg["occurrence"]
    event_cfg["participant_scope"] = "APPLICANT"
    event_cfg["registration_enabled"] = False
    event_cfg.setdefault("event_type", "SINGLE")
    event_cfg.setdefault("sequence_enforced", False)
    event_cfg.setdefault("default_allowed_type_codes", [])
    event_item = build_event_definition_item(event_cfg, 1, anchor_date)
    activities = event_item["activities"]

    start_offset = int(occurrence_cfg.get("start_offset_days", 0))
    end_offset = int(occurrence_cfg.get("end_offset_days", start_offset))
    occurrence_item, _ = build_occurrence_item(
        event_item["eventId"],
        {
            "day_offset": start_offset,
            "end_day_offset": end_offset,
            "seq": int(occurrence_cfg.get("seq", 1)),
        },
        anchor_date,
        False,
    )
    state = occurrence_cfg.get("state", "ACTIVE")
    occurrence_item["status"] = state
    occurrence_item.pop("completedAt", None)
    if state == "ACTIVE":
        occurrence_item["startedAt"] = f"{occurrence_item['startDate']}T06:00:00Z"
    else:
        occurrence_item.pop("startedAt", None)

    applicants_cfg = config["applicants"]
    status_mix = applicants_cfg["status_mix"]
    targets = [
        status
        for status in APPLICANT_STATUS_ORDER
        for _ in range(int(status_mix.get(status, 0)))
    ]
    if len(profiles) < len(targets):
        raise ValueError(
            f"Need {len(targets)} rider profiles not already in the tour; found {len(profiles)}"
        )
    # REGISTERED applicants first take profiles without a personal code, so the
    # allocation warning ("missing personal code") can be tested.
    gaps = int(applicants_cfg.get("include_personal_code_gaps", 0))
    without_code = [p for p in profiles if not p.get("personalCode")]
    with_code = [p for p in profiles if p.get("personalCode")]
    rng.shuffle(without_code)
    rng.shuffle(with_code)
    registered_count = int(status_mix.get("REGISTERED", 0))
    gap_profiles = without_code[: min(gaps, registered_count)]
    remaining = with_code + without_code[len(gap_profiles) :]
    ordered = []
    for status in targets:
        if status == "REGISTERED" and gap_profiles:
            ordered.append(gap_profiles.pop(0))
        else:
            ordered.append(remaining.pop(0))

    create_activity = _activity_with_effect(activities, "CREATE_PARTICIPANT")
    allocate_activity = _activity_with_effect(activities, "ALLOCATE_RIDER_ID")
    withdraw_activity = _activity_with_effect(activities, "WITHDRAW_PARTICIPANT")
    roommate_activity, roommate_field = _input_activity(activities, "PARTICIPANT_REF")

    pre_cfg = id_config["PRE_REGISTRATION"]
    rider_cfg = id_config["RIDER"]
    used_rider_numbers = {
        parse_sequence_number(rider_cfg, rider_id) for rider_id in existing_rider_ids
    } - {None}
    next_rider_number = max(used_rider_numbers or {rider_cfg["startAt"] - 1}) + 1
    start = datetime.fromisoformat(f"{occurrence_item['startDate']}T08:00:00+00:00")
    latest = datetime.combine(anchor_date, datetime.min.time(), tzinfo=timezone.utc)
    latest = max(start, latest.replace(hour=8))

    def stamp(index, step):
        moment = min(
            start + timedelta(hours=index * 2 + step * 24),
            latest + timedelta(minutes=index * 7 + step),
        )
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    applicants, records, tour_riders = [], [], []
    for index, (status, profile) in enumerate(zip(targets, ordered)):
        number = pre_cfg["startAt"] + index
        if number > pre_cfg["maxValue"]:
            raise ValueError("status_mix exceeds the PRE_REGISTRATION maxValue")
        pre_id = format_sequence_id(pre_cfg, number)
        created_at = stamp(index, 0)
        applicant = {
            "preRegistrationId": pre_id,
            "profileId": profile["profileId"],
            "status": "PRE_REGISTERED",
            "appliedAt": created_at,
            "statusUpdatedAt": created_at,
            "statusUpdatedBy": SIMULATION_ACTOR,
            "statusHistory": [
                {
                    "status": "PRE_REGISTERED",
                    "at": created_at,
                    "by": SIMULATION_ACTOR,
                    "source": "SELF_SERVICE",
                }
            ],
            "activityInputs": {},
            "createdAt": created_at,
            "updatedAt": created_at,
        }
        records.append(
            _sim_record(
                occurrence_item,
                create_activity,
                pre_id,
                created_at,
                method="SELF_SERVICE",
                scannedBy=profile["profileId"],
                statusAfter="PRE_REGISTERED",
            )
        )
        for step, target in enumerate(APPLICANT_STATUS_PATHS[status], 1):
            timestamp = stamp(index, step)
            before = applicant["status"]
            if target == "WITHDRAWN":
                activity, decision, method = withdraw_activity, None, "SELF_SERVICE"
                if activity is None:
                    raise ValueError(
                        "status_mix has WITHDRAWN but no WITHDRAW_PARTICIPANT activity"
                    )
            elif target == "REGISTERED":
                activity, decision, method = allocate_activity, None, "MANUAL"
            elif _payment_for(activities, before, target):
                # An online payment; build_tour_payment_data changes offline ones.
                activity = _payment_for(activities, before, target)
                decision, method = None, "PAYMENT"
            else:
                (activity, decision), method = (
                    _decision_for(activities, before, target),
                    "MANUAL",
                )
            allocated = None
            if target == "REGISTERED":
                if next_rider_number > rider_cfg["maxValue"]:
                    raise ValueError("REGISTERED applicants exceed the RIDER maxValue")
                allocated = format_sequence_id(rider_cfg, next_rider_number)
                next_rider_number += 1
            record = _sim_record(
                occurrence_item,
                activity,
                pre_id,
                timestamp,
                method=method,
                decision=decision,
                statusBefore=before,
                statusAfter=target,
                allocatedRiderId=allocated,
            )
            records.append(record)
            _set_applicant_status(
                applicant,
                target,
                timestamp,
                {
                    "eventId": event_item["eventId"],
                    "activityId": activity["activityId"],
                    "recordId": record["recordId"],
                    "decision": decision,
                    "source": "STAFF" if method == "MANUAL" else method,
                },
            )
            if allocated:
                applicant["riderId"] = allocated
                applicant["riderIdAllocatedAt"] = timestamp
                applicant["riderIdAllocatedBy"] = SIMULATION_ACTOR
                tour_riders.append(
                    {
                        "riderId": allocated,
                        "profileId": profile["profileId"],
                        "status": "REGISTERED",
                        "qrCodeData": profile.get("personalCode"),
                        "preRegistrationId": pre_id,
                        "registeredAt": timestamp,
                        "baggageStatus": "ACTIVE",
                        "createdAt": timestamp,
                        "updatedAt": timestamp,
                    }
                )
        applicants.append(applicant)

    # Inputs are recorded while the applicant was TOUR_FEE_PAID (before allocation).
    paid = [a for a in applicants if a["status"] in {"TOUR_FEE_PAID", "REGISTERED"}]
    rng.shuffle(paid)

    def capture(applicant, activity, field, value, hour):
        timestamp = applicant.get("tourFeePaidAt")[:11] + f"{hour:02d}:30:00Z"
        record = _sim_record(
            occurrence_item,
            activity,
            applicant["preRegistrationId"],
            timestamp,
            method="SELF_SERVICE",
            scannedBy=applicant["profileId"],
            inputs={field["key"]: value},
        )
        records.append(record)
        applicant["activityInputs"][activity["activityId"]] = {
            "inputs": {field["key"]: value},
            "recordId": record["recordId"],
            "recordedAt": timestamp,
        }

    roommates_cfg = applicants_cfg.get("roommates") or {}
    if roommate_activity and (
        roommates_cfg.get("mutual_pairs") or roommates_cfg.get("one_way")
    ):
        pairs = int(roommates_cfg.get("mutual_pairs", 0))
        pool = list(paid)
        for _ in range(pairs):
            first, second = pool.pop(), pool.pop()
            capture(
                first,
                roommate_activity,
                roommate_field,
                second["preRegistrationId"],
                10,
            )
            capture(
                second,
                roommate_activity,
                roommate_field,
                first["preRegistrationId"],
                10,
            )
        for _ in range(int(roommates_cfg.get("one_way", 0))):
            chooser = pool.pop()
            target = rng.choice([a for a in paid if a is not chooser])
            capture(
                chooser,
                roommate_activity,
                roommate_field,
                target["preRegistrationId"],
                11,
            )
    # Each priced add-on is its own activity: paid (online) or opted out.
    by_id = {activity["activityId"]: activity for activity in activities}
    for activity_id, mix in (applicants_cfg.get("addons") or {}).items():
        paid_count = int(mix.get("paid", 0))
        chosen = rng.sample(paid, paid_count + int(mix.get("opted_out", 0)))
        for index, applicant in enumerate(chosen):
            opted_out = index >= paid_count
            records.append(
                _sim_record(
                    occurrence_item,
                    by_id[activity_id],
                    applicant["preRegistrationId"],
                    applicant["tourFeePaidAt"][:11] + "12:30:00Z",
                    method="SELF_SERVICE" if opted_out else "PAYMENT",
                    scannedBy=applicant["profileId"] if opted_out else None,
                    outcome="OPTED_OUT" if opted_out else None,
                )
            )

    rider_tours = []
    for applicant in applicants:
        row = {
            "profileId": applicant["profileId"],
            "tourId": tour_id,
            "status": applicant["status"],
            "preRegistrationId": applicant["preRegistrationId"],
            "updatedAt": applicant["updatedAt"],
        }
        if applicant.get("riderId"):
            row["riderId"] = applicant["riderId"]
        for source, target in RIDER_TOURS_MILESTONES.items():
            if applicant.get(source):
                row[target] = applicant[source]
        rider_tours.append(row)

    tour_update = {
        "idSequenceConfig": id_config,
        "preRegistrationSeq": len(applicants),
        "riderSeq": max(0, next_rider_number - rider_cfg["startAt"]),
        "registrationOpen": state == "ACTIVE",
        "registrationEventId": event_item["eventId"] if state == "ACTIVE" else None,
    }
    return {
        "event": event_item,
        "occurrence": occurrence_item,
        "applicants": applicants,
        "records": records,
        "tour_riders": [
            {k: v for k, v in item.items() if v is not None} for item in tour_riders
        ],
        "rider_tours": rider_tours,
        "tour_update": tour_update,
    }


def clean_tour_registration_data(dynamodb, stack_name, tour_id, event_id):
    """Remove applicants, their RiderTours rows and riders, the event and the ID lock."""
    applicant_table = get_table(dynamodb, stack_name, "TourApplicant", tour_id=tour_id)
    applicants = scan_table_items(applicant_table)
    delete_items(
        applicant_table,
        [{"preRegistrationId": a["preRegistrationId"]} for a in applicants],
    )

    rider_tours_table = get_table(dynamodb, stack_name, "RiderTours")
    rows = []
    kwargs = {
        "IndexName": "TourStatusIndex",
        "KeyConditionExpression": Key("tourId").eq(tour_id),
    }
    while True:
        response = rider_tours_table.query(**kwargs)
        rows.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            break
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    delete_items(
        rider_tours_table,
        [{"profileId": r["profileId"], "tourId": tour_id} for r in rows],
    )

    rider_table = get_table(dynamodb, stack_name, "TourRider", tour_id=tour_id)
    riders = [r for r in scan_table_items(rider_table) if r.get("preRegistrationId")]
    delete_items(rider_table, [{"riderId": r["riderId"]} for r in riders])

    clean_event_data(dynamodb, stack_name, tour_id, [event_id])
    get_table(dynamodb, stack_name, "TourMaster").update_item(
        Key={"tourId": tour_id},
        UpdateExpression=(
            "SET registrationOpen = :false REMOVE registrationEventId, idSequenceConfig, "
            "idSequenceLockedAt, preRegistrationSeq, riderSeq"
        ),
        ExpressionAttributeValues={":false": False},
    )
    logger.info(
        "  Cleaned %s applicant(s), %s RiderTours row(s), %s allocated rider(s)",
        len(applicants),
        len(rows),
        len(riders),
    )


def run_tour_registration_scenario(args, config, stack_name, region, seed):
    """Execute the tour registration (APPLICANT event) simulation scenario."""
    scenario = get_scenario_metadata(config)
    if region:
        # Read by the payment layer when it is imported.
        os.environ["AWS_DEFAULT_REGION"] = region
    validate_tour_registration_scenario(config)
    tour_id = config["tour"]["tour_id"]
    event_id = config["event"]["event_id"]
    anchor_date = resolve_anchor_date(config)
    print_run_header(
        scenario.get("name", "Unnamed"),
        stack_name,
        seed,
        args.dry_run,
        extra_lines=[
            f"Tour                   : {tour_id}",
            f"Anchor date ('today')  : {anchor_date.isoformat()}",
        ],
    )
    _, dynamodb = create_dynamodb_session(region)
    rng = random.Random(seed)

    # Before any write, also for --dry-run and --clean-only.
    payments = _payments_module() if config.get("payments") else None
    settings = None
    if payments:
        try:
            settings = payments.require_mock_stack(config, stack_name, dynamodb)
        except payments.PaymentGuardError as error:
            logger.error("%s", error)
            sys.exit(1)

    tour = fetch_tour(dynamodb, stack_name, tour_id)
    if not tour or tour.get("status") != "OPEN" or not tour.get("provisionedAt"):
        logger.error("Tour '%s' must exist, be provisioned and in OPEN status", tour_id)
        sys.exit(1)

    clean = (
        args.clean
        or args.clean_only
        or (config.get("options") or {}).get("clean_before_load")
    )

    def clean_all():
        clean_tour_registration_data(dynamodb, stack_name, tour_id, event_id)
        if payments:
            counts = payments.clean_payment_data(dynamodb, stack_name, tour_id)
            logger.info("  Cleaned payment items: %s", counts)

    if args.clean_only:
        clean_all()
        logger.info("Clean-only complete.")
        return
    if tour.get("idSequenceConfig") and not clean:
        logger.error(
            "Tour '%s' already issued IDs; run with --clean (or options.clean_before_load)",
            tour_id,
        )
        sys.exit(1)

    config_table = get_table(dynamodb, stack_name, "AppConfig")
    default_item = (
        config_table.get_item(
            Key={"configType": "ID_SEQUENCE", "configId": "DEFAULT"}
        ).get("Item")
        or {}
    )
    default_cfg = json.loads(
        json.dumps(default_item.get("config") or BUILT_IN_ID_SEQUENCE, default=int)
    )
    id_config = resolve_id_sequence(default_cfg, config.get("id_sequence"))

    applicant_profiles = (
        {
            a.get("profileId")
            for a in scan_table_items(
                get_table(dynamodb, stack_name, "TourApplicant", tour_id=tour_id)
            )
        }
        if not clean
        else set()
    )
    riders = scan_table_items(
        get_table(dynamodb, stack_name, "TourRider", tour_id=tour_id)
    )
    if clean:
        riders = [r for r in riders if not r.get("preRegistrationId")]
    taken_profiles = applicant_profiles | {r.get("profileId") for r in riders}
    profiles = [
        p
        for p in fetch_rider_profiles(dynamodb, stack_name)
        if p.get("profileId") not in taken_profiles
    ]
    data = build_tour_registration_data(
        config, profiles, [r["riderId"] for r in riders], id_config, anchor_date, rng
    )
    logger.info(
        "Built %s applicant(s), %s record(s), %s allocated rider(s)",
        len(data["applicants"]),
        len(data["records"]),
        len(data["tour_riders"]),
    )
    payment_data = None
    if payments:
        payment_data = payments.build_tour_payment_data(
            config, data, settings, anchor_date, rng
        )
        logger.info(
            "Built %s payment order(s), %s attempt(s), %s refund(s)",
            len(payment_data["orders"]),
            len(payment_data["attempts"]),
            len(payment_data["refunds"]),
        )
        if payment_data["bank_rows"]:
            path = os.path.join(args.output_dir, "tour_registration_bank_statement.csv")
            payments.write_bank_csv(payment_data["bank_rows"], path)
            logger.info("  Written: %s (upload it in the management app)", path)

    if args.dry_run:
        if payments:
            for name, items in (
                ("orders", payments.table_items(payment_data)),
                ("lookup", payment_data["lookups"] + payment_data["mock_records"]),
                ("reconciliation", payments.reconciliation_items(payment_data)),
            ):
                write_json(
                    items,
                    os.path.join(
                        args.output_dir, f"tour_registration_payment_{name}.json"
                    ),
                )
        for name in (
            "event",
            "occurrence",
            "applicants",
            "records",
            "tour_riders",
            "rider_tours",
            "tour_update",
        ):
            write_json(
                data[name],
                os.path.join(args.output_dir, f"tour_registration_{name}.json"),
            )
        logger.info("Dry run complete. No data written to DynamoDB.")
        return

    if clean:
        logger.info("Cleaning existing registration data...")
        clean_all()
    if config.get("id_sequence"):
        config_table.put_item(
            Item={
                "configType": "ID_SEQUENCE",
                "configId": f"TOUR#{tour_id}",
                "enabled": True,
                "version": 1,
                "config": config["id_sequence"],
                "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "updatedBy": SIMULATION_ACTOR,
            }
        )
    for table_name, items, scoped in (
        ("Event", [data["event"]], True),
        ("EventOccurrence", [data["occurrence"]], True),
        ("TourApplicant", data["applicants"], True),
        ("EventActivityLogs", data["records"], True),
        ("TourRider", data["tour_riders"], True),
        ("RiderTours", data["rider_tours"], False),
    ):
        full_name = build_table_name(
            stack_name, table_name, tour_id=tour_id if scoped else None
        )
        loaded, failed = load_to_dynamodb(dynamodb, full_name, items)
        logger.info("  %s: loaded %s, failed %s", full_name, loaded, failed)
    update = data["tour_update"]
    names = ["idSequenceConfig", "preRegistrationSeq", "riderSeq", "registrationOpen"]
    if payments:
        counts = payments.load_payment_data(dynamodb, stack_name, tour_id, payment_data)
        for table_name, count in counts.items():
            logger.info("  %s: loaded %s", table_name, count)
        if update.get("paymentsEnabled"):
            names.append("paymentsEnabled")
    expression = (
        "SET " + ", ".join(f"{n} = :{n}" for n in names) + ", idSequenceLockedAt = :now"
    )
    values = {f":{n}": update[n] for n in names}
    values[":now"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if update["registrationEventId"]:
        expression += ", registrationEventId = :registrationEventId"
        values[":registrationEventId"] = update["registrationEventId"]
    else:
        expression += " REMOVE registrationEventId"
    get_table(dynamodb, stack_name, "TourMaster").update_item(
        Key={"tourId": tour_id},
        UpdateExpression=expression,
        ExpressionAttributeValues=values,
    )
    logger.info("Tour registration data generation complete!")
