"""``event_data_generation``: events, occurrences, activity records and hotels."""

import os
import random
import sys
from datetime import datetime, timedelta, timezone

from sim_common import (
    SCENARIO_TYPE_EVENT_DATA,
    build_table_name,
    create_dynamodb_session,
    fetch_tour,
    fetch_tour_riders,
    get_scenario_metadata,
    get_scenario_type,
    load_to_dynamodb,
    logger,
    print_run_header,
    require_list,
    require_mapping,
    validate_scenario_contract,
    write_json,
)
from events_common import (
    build_event_definition_item,
    build_occurrence_item,
    clean_event_data,
    resolve_anchor_date,
)


def validate_event_data_scenario(config):
    """Validate the generic event-engine simulation scenario structure.

    This only validates shape/structure — event, activity, and occurrence
    *content* is entirely scenario-config driven and is never hardcoded here.
    """
    validate_scenario_contract(config)
    if get_scenario_type(config) != SCENARIO_TYPE_EVENT_DATA:
        raise ValueError(f"scenario.type must be '{SCENARIO_TYPE_EVENT_DATA}'")

    tour_cfg = require_mapping(config, "tour", "config")
    if not tour_cfg.get("tour_id"):
        raise ValueError("tour.tour_id is required")

    events_cfg = require_list(config, "events", "config")
    event_ids = set()
    for event_index, event_cfg in enumerate(events_cfg, 1):
        context = f"events[{event_index}]"
        if not isinstance(event_cfg, dict):
            raise ValueError(f"{context} must be a mapping")

        event_id = event_cfg.get("event_id")
        if not event_id:
            raise ValueError(f"{context}.event_id is required")
        if event_id in event_ids:
            raise ValueError(f"Duplicate event_id '{event_id}' in events")
        event_ids.add(event_id)

        for required_field in (
            "event_name",
            "event_type",
            "location",
            "sequence_enforced",
            "default_allowed_type_codes",
        ):
            if required_field not in event_cfg:
                raise ValueError(f"{context}.{required_field} is required")

        activities_cfg = require_list(event_cfg, "activities", context)
        for activity_index, activity_cfg in enumerate(activities_cfg, 1):
            if not isinstance(activity_cfg, dict):
                raise ValueError(
                    f"{context}.activities[{activity_index}] must be a mapping"
                )
            for required_field in ("activity_id", "name", "sequence_no"):
                if required_field not in activity_cfg:
                    raise ValueError(
                        f"{context}.activities[{activity_index}].{required_field} is required"
                    )

        occurrences_cfg = require_list(event_cfg, "occurrences", context)
        for occ_index, occurrence_cfg in enumerate(occurrences_cfg, 1):
            if not isinstance(occurrence_cfg, dict):
                raise ValueError(
                    f"{context}.occurrences[{occ_index}] must be a mapping"
                )
            for required_field in ("day_offset", "seq"):
                if required_field not in occurrence_cfg:
                    raise ValueError(
                        f"{context}.occurrences[{occ_index}].{required_field} is required"
                    )

    for hotel_index, hotel_cfg in enumerate(config.get("hotels") or [], 1):
        if not hotel_cfg.get("hotel_id"):
            raise ValueError(f"hotels[{hotel_index}].hotel_id is required")

    room_allocation_cfg = config.get("room_allocation")
    if room_allocation_cfg is not None:
        require_list(room_allocation_cfg, "nights", "room_allocation")


EVENT_RECORD_OUTCOME_COMPLETED = "COMPLETED"
EVENT_RECORD_OUTCOME_OPTED_OUT = "OPTED_OUT"


def build_hotel_items(config):
    """Build Hotel-{tourId} items from the scenario's optional 'hotels' list."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    items = []
    for hotel_cfg in config.get("hotels") or []:
        items.append(
            {
                "hotelId": hotel_cfg["hotel_id"],
                "name": hotel_cfg.get("name", hotel_cfg["hotel_id"]),
                "city": hotel_cfg.get("city"),
                "address": hotel_cfg.get("address"),
                "contact": hotel_cfg.get("contact"),
                "notes": hotel_cfg.get("notes"),
                "createdAt": now,
                "updatedAt": now,
            }
        )
    return [{k: v for k, v in item.items() if v is not None} for item in items]


def build_room_allocation_items(config, anchor_date, rider_ids):
    """
    Build RoomAllocation-{tourId} items from the scenario's optional
    'room_allocation' section, assigning riders round-robin into
    reciprocally-shared rooms of the configured capacity, one hotel per
    configured night.
    """
    room_cfg = config.get("room_allocation")
    if not room_cfg:
        return []

    room_capacity = int(room_cfg.get("room_capacity", 2))
    room_number_start = int(room_cfg.get("room_number_start", 201))
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    items = []
    for night_cfg in room_cfg["nights"]:
        if "day_offset" not in night_cfg or "hotel_id" not in night_cfg:
            raise ValueError(
                "room_allocation.nights entries require day_offset and hotel_id"
            )

        stay_date = (
            anchor_date + timedelta(days=int(night_cfg["day_offset"]))
        ).isoformat()
        hotel_id = night_cfg["hotel_id"]

        room_no = room_number_start
        for group_start in range(0, len(rider_ids), room_capacity):
            room_riders = rider_ids[group_start : group_start + room_capacity]
            for rider_id in room_riders:
                items.append(
                    {
                        "stayDate": stay_date,
                        "riderId": rider_id,
                        "hotelId": hotel_id,
                        "roomNo": str(room_no),
                        "roomCapacity": room_capacity,
                        "sharingWith": [r for r in room_riders if r != rider_id],
                        "source": "MANUAL",
                        "createdAt": now,
                        "updatedAt": now,
                    }
                )
            room_no += 1

    return items


def _sequenced_enabled_activities(event_item, up_to_activity_id=None):
    """Return the event's activities in sequence order, optionally truncated."""
    activities = sorted(
        (a for a in event_item["activities"] if a.get("enabled", True)),
        key=lambda a: a["sequenceNo"],
    )
    if up_to_activity_id is None:
        return activities
    activity_by_id = {a["activityId"]: a for a in event_item["activities"]}
    limit_seq = activity_by_id[up_to_activity_id]["sequenceNo"]
    return [a for a in activities if a["sequenceNo"] <= limit_seq]


def _pick_variant(variant_options, variant_split, rng):
    """Pick a variant option, honouring an optional variant->ratio split."""
    if not variant_options:
        return None
    if not variant_split:
        return rng.choice(variant_options)
    roll = rng.random()
    cumulative = 0.0
    for variant, ratio in variant_split.items():
        cumulative += ratio
        if roll <= cumulative:
            return variant
    return variant_options[-1]


def _activity_scan_timestamp(occurrence_date, activity_seq, rng):
    """Build a deterministic-ish scan timestamp spread across an event day."""
    total_minutes = 360 + activity_seq * 15 + rng.randint(0, 10)
    hour, minute = divmod(total_minutes % (24 * 60), 60)
    second = rng.randint(0, 59)
    return f"{occurrence_date}T{hour:02d}:{minute:02d}:{second:02d}Z"


def build_activity_records_for_occurrence(
    event_item,
    occurrence_item,
    day_offset,
    rider_ids,
    occurrence_cfg,
    seed_in_progress,
    rng,
):
    """
    Generate EventActivityLogs items for one occurrence, entirely from its
    scenario-config 'progress' (past/completed occurrences) or 'in_progress'
    (today's occurrence, opt-in via --include-in-progress) block.

    Future/untouched occurrences and today's occurrence without seeding
    produce no records, leaving the occurrence available for manual
    QR-scan testing from its current state.
    """
    if day_offset < 0:
        return _build_full_progress_records(
            event_item, occurrence_item, rider_ids, occurrence_cfg, rng
        )

    if day_offset == 0 and seed_in_progress:
        in_progress_cfg = occurrence_cfg.get("in_progress")
        if in_progress_cfg:
            return _build_in_progress_records(
                event_item,
                occurrence_item,
                rider_ids,
                in_progress_cfg,
                rng,
            )

    return []


def _build_full_progress_records(
    event_item, occurrence_item, rider_ids, occurrence_cfg, rng
):
    """Every rider completes the full activity sequence (historical occurrence)."""
    records = []
    activity_outcomes_cfg = (occurrence_cfg.get("progress") or {}).get(
        "activity_outcomes", {}
    )

    for activity in _sequenced_enabled_activities(event_item):
        outcome_cfg = activity_outcomes_cfg.get(activity["activityId"], {})
        opted_out_ratio = (
            outcome_cfg.get("opted_out_ratio", 0) if activity.get("allowOptOut") else 0
        )
        opted_out_count = round(opted_out_ratio * len(rider_ids))
        opted_out_riders = (
            set(rng.sample(rider_ids, opted_out_count)) if opted_out_count else set()
        )
        variant_split = outcome_cfg.get("variant_split")

        for rider_id in rider_ids:
            outcome = (
                EVENT_RECORD_OUTCOME_OPTED_OUT
                if rider_id in opted_out_riders
                else EVENT_RECORD_OUTCOME_COMPLETED
            )
            variant_selected = None
            if outcome == EVENT_RECORD_OUTCOME_COMPLETED and activity.get(
                "variantOptions"
            ):
                variant_selected = _pick_variant(
                    activity["variantOptions"], variant_split, rng
                )
            timestamp = _activity_scan_timestamp(
                occurrence_item["date"], activity["sequenceNo"], rng
            )
            records.append(
                _build_activity_record(
                    event_item,
                    occurrence_item,
                    activity,
                    rider_id,
                    timestamp,
                    outcome,
                    variant_selected,
                )
            )

    return records


def _build_in_progress_records(
    event_item, occurrence_item, rider_ids, in_progress_cfg, rng
):
    """
    Distribute riders across "furthest activity reached" buckets so a tester
    can pick up manual scanning immediately for every rider not yet assigned
    a bucket (mirrors the ride check-in scenario's 'in_progress' shape).
    """
    records = []
    activity_distribution = in_progress_cfg.get("activity_distribution", {})
    available = list(rider_ids)
    rng.shuffle(available)

    for activity_id, count in activity_distribution.items():
        group_riders = available[:count]
        available = available[count:]
        activities_to_complete = _sequenced_enabled_activities(
            event_item, up_to_activity_id=activity_id
        )

        for rider_id in group_riders:
            for activity in activities_to_complete:
                timestamp = _activity_scan_timestamp(
                    occurrence_item["date"], activity["sequenceNo"], rng
                )
                variant_selected = _pick_variant(
                    activity.get("variantOptions"), None, rng
                )
                records.append(
                    _build_activity_record(
                        event_item,
                        occurrence_item,
                        activity,
                        rider_id,
                        timestamp,
                        EVENT_RECORD_OUTCOME_COMPLETED,
                        variant_selected,
                    )
                )

    if available:
        logger.info(
            "Note: %s rider(s) left with no activity records for %s (available for manual "
            "scanning from the start)",
            len(available),
            occurrence_item["occurrenceId"],
        )

    return records


def _build_activity_record(
    event_item,
    occurrence_item,
    activity,
    rider_id,
    timestamp,
    outcome,
    variant_selected,
):
    """Build a single EventActivityLogs item."""
    record = {
        "occurrenceId": occurrence_item["occurrenceId"],
        "recordId": f"{rider_id}#{activity['activityId']}#{timestamp}",
        "eventId": event_item["eventId"],
        "activityId": activity["activityId"],
        "activityName": activity["name"],
        "riderId": rider_id,
        "outcome": outcome,
        "variantSelected": variant_selected,
        "scannedBy": "simulation-script",
        "method": "QR_SCAN",
        "timestamp": timestamp,
        "syncedAt": timestamp,
        "isFlagged": False,
        "createdAt": timestamp,
    }
    allowed_type_codes = (
        activity.get("allowedTypeCodes")
        or event_item.get("defaultAllowedTypeCodes")
        or []
    )
    if allowed_type_codes:
        record["typeCode"] = allowed_type_codes[0]
    return {k: v for k, v in record.items() if v is not None}


def run_event_data_scenario(args, config, stack_name, region, seed):
    """Execute the generic event-engine simulation scenario."""
    scenario = get_scenario_metadata(config)
    validate_event_data_scenario(config)

    tour_id = config["tour"]["tour_id"]
    anchor_date = resolve_anchor_date(config)
    seed_in_progress = args.include_in_progress or args.in_progress_only

    print_run_header(
        scenario.get("name", "Unnamed"),
        stack_name,
        seed,
        args.dry_run,
        extra_lines=[
            f"Tour                   : {tour_id}",
            f"Anchor date ('today')  : {anchor_date.isoformat()}",
            f"Seed in-progress scans : {seed_in_progress}",
            f"In-progress only       : {args.in_progress_only}",
        ],
    )

    _, dynamodb = create_dynamodb_session(region)
    rng = random.Random(seed)

    logger.info("Fetching tour from TourMaster...")
    tour = fetch_tour(dynamodb, stack_name, tour_id)
    if not tour:
        logger.error(
            "  Tour '%s' not found in %s",
            tour_id,
            build_table_name(stack_name, "TourMaster"),
        )
        sys.exit(1)
    logger.info("  Found: %s (status: %s)", tour.get("name"), tour.get("status"))

    if args.clean_only:
        event_ids = [event["event_id"] for event in config["events"]]
        clean_event_data(dynamodb, stack_name, tour_id, event_ids)
        logger.info("Clean-only complete.")
        return

    riders_cfg = config.get("riders", {})
    logger.info("Fetching existing tour riders from TourRider...")
    rider_ids = fetch_tour_riders(
        dynamodb,
        stack_name,
        tour_id,
        status_in=riders_cfg.get("status_in", ["REGISTERED"]),
        limit=riders_cfg.get("limit"),
    )
    if not rider_ids:
        logger.error(
            "No matching riders found in TourRider table for this tour. Run a tour-data "
            "scenario (e.g. tot_2026.yaml) first."
        )
        sys.exit(1)
    logger.info(
        "  Using %s rider(s): %s..%s", len(rider_ids), rider_ids[0], rider_ids[-1]
    )

    hotel_items = build_hotel_items(config)
    room_allocation_items = build_room_allocation_items(config, anchor_date, rider_ids)

    event_items = []
    occurrence_meta = []  # list of (event_item, occurrence_item, meta, occurrence_cfg)
    occurrences_by_key = {}

    for event_index, event_cfg in enumerate(config["events"], 1):
        event_item = build_event_definition_item(event_cfg, event_index, anchor_date)
        event_items.append(event_item)

        for occurrence_cfg in event_cfg["occurrences"]:
            occurrence_item, meta = build_occurrence_item(
                event_item["eventId"],
                occurrence_cfg,
                anchor_date,
                seed_in_progress,
            )
            occurrences_by_key[
                (event_item["eventId"], meta["day_offset"], meta["seq"])
            ] = occurrence_item
            occurrence_meta.append((event_item, occurrence_item, meta, occurrence_cfg))

    # Second pass: resolve linkedOccurrenceRef pairs (e.g. Baggage Loading <-> Unloading)
    for _, occurrence_item, meta, _ in occurrence_meta:
        linked_event_id = meta.get("linked_event_id")
        if not linked_event_id:
            continue
        linked = occurrences_by_key.get(
            (linked_event_id, meta["day_offset"], meta["seq"])
        )
        if linked:
            occurrence_item["linkedOccurrenceRef"] = linked["occurrenceId"]
        else:
            logger.warning(
                "  No matching occurrence in '%s' for day_offset=%s, seq=%s to link with %s",
                linked_event_id,
                meta["day_offset"],
                meta["seq"],
                occurrence_item["occurrenceId"],
            )

    activity_records = []
    for event_item, occurrence_item, meta, occurrence_cfg in occurrence_meta:
        if args.in_progress_only and meta["day_offset"] != 0:
            continue
        activity_records.extend(
            build_activity_records_for_occurrence(
                event_item,
                occurrence_item,
                meta["day_offset"],
                rider_ids,
                occurrence_cfg,
                seed_in_progress,
                rng,
            )
        )

    occurrences_to_write = [
        occurrence_item
        for _, occurrence_item, meta, _ in occurrence_meta
        if not args.in_progress_only or meta["day_offset"] == 0
    ]

    logger.info(
        "Built %s event definition(s), %s occurrence(s), %s activity record(s)",
        len(event_items),
        len(occurrences_to_write),
        len(activity_records),
    )

    if args.dry_run:
        logger.info("Writing JSON files to %s/", args.output_dir)
        if not args.in_progress_only:
            write_json(event_items, os.path.join(args.output_dir, "events.json"))
            write_json(hotel_items, os.path.join(args.output_dir, "hotels.json"))
            write_json(
                room_allocation_items,
                os.path.join(args.output_dir, "room_allocations.json"),
            )
        write_json(
            occurrences_to_write,
            os.path.join(args.output_dir, "event_occurrences.json"),
        )
        write_json(
            activity_records,
            os.path.join(args.output_dir, "event_activity_records.json"),
        )
        logger.info("Dry run complete. No data written to DynamoDB.")
        return

    if not args.in_progress_only:
        logger.info("Cleaning existing data for the scenario events...")
        clean_event_data(
            dynamodb, stack_name, tour_id, [e["eventId"] for e in event_items]
        )

    logger.info("Loading data to DynamoDB...")

    if not args.in_progress_only:
        table_name = build_table_name(stack_name, "Hotel", tour_id=tour_id)
        logger.info("  Loading %s hotel(s) to %s...", len(hotel_items), table_name)
        loaded, failed = load_to_dynamodb(dynamodb, table_name, hotel_items)
        logger.info("    Loaded: %s, Failed: %s", loaded, failed)

        table_name = build_table_name(stack_name, "RoomAllocation", tour_id=tour_id)
        logger.info(
            "  Loading %s room allocation(s) to %s...",
            len(room_allocation_items),
            table_name,
        )
        loaded, failed = load_to_dynamodb(dynamodb, table_name, room_allocation_items)
        logger.info("    Loaded: %s, Failed: %s", loaded, failed)

        table_name = build_table_name(stack_name, "Event", tour_id=tour_id)
        logger.info(
            "  Loading %s event definition(s) to %s...", len(event_items), table_name
        )
        loaded, failed = load_to_dynamodb(dynamodb, table_name, event_items)
        logger.info("    Loaded: %s, Failed: %s", loaded, failed)
    else:
        logger.info("  Skipping Event/Hotel/RoomAllocation writes (--in-progress-only)")

    table_name = build_table_name(stack_name, "EventOccurrence", tour_id=tour_id)
    logger.info(
        "  Loading %s occurrence(s) to %s...", len(occurrences_to_write), table_name
    )
    loaded, failed = load_to_dynamodb(dynamodb, table_name, occurrences_to_write)
    logger.info("    Loaded: %s, Failed: %s", loaded, failed)

    table_name = build_table_name(stack_name, "EventActivityLogs", tour_id=tour_id)
    logger.info(
        "  Loading %s activity record(s) to %s...", len(activity_records), table_name
    )
    loaded, failed = load_to_dynamodb(dynamodb, table_name, activity_records)
    logger.info("    Loaded: %s, Failed: %s", loaded, failed)

    logger.info("Event data generation complete!")
