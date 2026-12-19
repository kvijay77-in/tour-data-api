"""``tour_data_generation``: tour riders, rides and check-ins."""

import logging
import os
import random
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from botocore.exceptions import ClientError

from sim_common import (
    SCENARIO_TYPE_TOUR_DATA,
    build_table_name,
    create_dynamodb_session,
    fetch_table_items,
    fetch_tour,
    get_scenario_metadata,
    get_scenario_type,
    get_table,
    load_to_dynamodb,
    logger,
    parse_sequence_number,
    print_run_header,
    resolve_selection_filter,
    validate_scenario_contract,
    write_json,
)


def validate_tour_data_scenario(config):
    """Validate the common contract for the tour data generation scenario."""
    validate_scenario_contract(config)
    if get_scenario_type(config) != SCENARIO_TYPE_TOUR_DATA:
        raise ValueError(f"scenario.type must be '{SCENARIO_TYPE_TOUR_DATA}'")
    if "tour" not in config or "tour_riders" not in config or "rides" not in config:
        raise ValueError(
            "Tour data scenario requires tour, tour_riders, and rides sections"
        )


def fetch_eligible_rider_profiles(dynamodb, stack_name, config, select_path=None):
    """Fetch rider profiles as per the filter defined in the scenario selection section."""

    target = "RiderProfile"
    if select_path is None:
        selection = config["selection"]
    else:
        selection = config[select_path]["selection"]

    logger.info("Validating selection filter for selection...")

    logger.info("Fetching rider profiles from RiderProfile...")
    eligible_profiles = fetch_table_items(
        dynamodb,
        stack_name,
        target,
        filter_expression=resolve_selection_filter(selection.get("filter")),
    )

    logger.info("  Found %s eligible profiles", len(eligible_profiles))
    return eligible_profiles


# ============================================================================
# DATA GENERATION — TOUR-SPECIFIC ONLY
# ============================================================================


def select_tour_riders(profiles, count, rng):
    """
    Select riders from existing profile pool and assign tour-specific
    rider IDs (R1, R2, ... R{count}).
    """
    if count > len(profiles):
        logger.error(
            "  Requested %s riders but only %s profiles available", count, len(profiles)
        )
        sys.exit(1)

    selected = rng.sample(profiles, count)

    tour_riders = []
    for i, profile in enumerate(selected, 1):
        logger.debug(
            "  Selected %s (%s) as R%s",
            profile["profileId"],
            profile.get("personalCode"),
            i,
        )
        tour_riders.append(
            {
                "rider_id": f"R{i}",
                "profile_id": profile["profileId"],
                "status": "REGISTERED",
                "qr_code_data": f"R{i}",
                "registered_at": "2026-01-15T00:00:00Z",
                "created_at": "2026-01-15T00:00:00Z",
                "updated_at": "2026-01-15T00:00:00Z",
            }
        )

    return tour_riders


def _offset_time_hhmm(base_time, offset_minutes):
    """Return HH:MM offset from a base HH:MM time."""
    hour, minute = _parse_flag_off(base_time)
    total_minutes = max(0, hour * 60 + minute + offset_minutes)
    return f"{(total_minutes // 60) % 24:02d}:{total_minutes % 60:02d}"


def _offset_timestamp(base_date, base_time, offset_minutes):
    """Return ISO timestamp offset from a base date/time pair."""
    hour, minute = _parse_flag_off(base_time)
    base_dt = datetime.fromisoformat(f"{base_date}T{hour:02d}:{minute:02d}:00+00:00")
    shifted = base_dt + timedelta(minutes=offset_minutes)
    return shifted.strftime("%Y-%m-%dT%H:%M:%SZ")


def _derive_close_time(flag_off_time, stages_cfg, fallback_minutes=720):
    """Derive ride close time from the latest planned pit-stop window."""
    latest_window_end = None
    for stage_def in stages_cfg:
        if stage_def.get("type") != "PIT_STOP":
            continue
        estimated_open = int(stage_def.get("estimated_open_time", 0))
        duration = int(stage_def.get("pit_stop_duration", 0))
        latest_window_end = max(latest_window_end or 0, estimated_open + duration)

    return _offset_time_hhmm(flag_off_time, latest_window_end or fallback_minutes)


def _build_stages_for_ride(stage_templates, stage_count):
    """Build ordered stage definitions for a ride using start/pit/finish rules.

    Stage count includes start and finish. Pit stops are selected from
    templates in order and truncated to fit the requested count.
    """
    if stage_count < 2:
        raise ValueError("stage_count must be at least 2 (START and FINISH)")

    starts = [s for s in stage_templates if s.get("type") == "START"]
    finishes = [s for s in stage_templates if s.get("type") == "FINISH"]
    pit_stops = [s for s in stage_templates if s.get("type") == "PIT_STOP"]

    if not starts:
        raise ValueError("Stage templates must include a START stage")
    if not finishes:
        raise ValueError("Stage templates must include a FINISH stage")

    required_pit_stops = stage_count - 2
    if required_pit_stops > len(pit_stops):
        raise ValueError(
            f"Requested stage_count={stage_count} but only {len(pit_stops)} "
            "PIT_STOP definitions are available"
        )

    selected = [starts[0], *pit_stops[:required_pit_stops], finishes[-1]]
    return selected


def _apply_pit_stop_distances(stage_defs, pit_stop_distances):
    """Apply ride-level pit-stop distances to selected stage definitions.

    Supported formats for pit_stop_distances_from_start:
      - dict keyed by pit-stop stage name (e.g., PS1: 45)
      - dict keyed by pit-stop order 1..N (as int or string)
      - list in pit-stop order (index 0 -> first pit stop)
    """
    if pit_stop_distances is None:
        return stage_defs

    pit_stops = [s for s in stage_defs if s.get("type") == "PIT_STOP"]
    pit_stop_names = [s.get("name") for s in pit_stops]
    pit_stop_count = len(pit_stops)

    if isinstance(pit_stop_distances, list):
        if len(pit_stop_distances) > pit_stop_count:
            raise ValueError(
                "pit_stop_distances_from_start has more entries than "
                f"available PIT_STOP stages ({len(pit_stop_distances)} > {pit_stop_count})"
            )
    elif isinstance(pit_stop_distances, dict):
        for key in pit_stop_distances.keys():
            if key in pit_stop_names:
                continue

            key_str = str(key)
            if key_str.isdigit() and 1 <= int(key_str) <= pit_stop_count:
                continue

            raise ValueError(
                "Invalid pit_stop_distances_from_start key "
                f"'{key}'. Use pit-stop names {pit_stop_names} or "
                f"pit-stop order 1..{pit_stop_count}."
            )
    else:
        raise ValueError("pit_stop_distances_from_start must be a list or dict")

    updated = []
    pit_stop_idx = 0
    for stage_def in stage_defs:
        stage_copy = dict(stage_def)

        if stage_copy.get("type") == "PIT_STOP":
            pit_stop_idx += 1
            distance = None

            if isinstance(pit_stop_distances, list):
                if pit_stop_idx <= len(pit_stop_distances):
                    distance = pit_stop_distances[pit_stop_idx - 1]
            else:
                stage_name = stage_copy.get("name")
                if stage_name in pit_stop_distances:
                    distance = pit_stop_distances[stage_name]
                elif pit_stop_idx in pit_stop_distances:
                    distance = pit_stop_distances[pit_stop_idx]
                elif str(pit_stop_idx) in pit_stop_distances:
                    distance = pit_stop_distances[str(pit_stop_idx)]

            if distance is not None:
                stage_copy["distance_from_start"] = distance

        updated.append(stage_copy)

    return updated


def _build_stage(stage_def, idx, base_date, flag_off_time, ride_status):
    """Build a simulated stage record with pit-stop planning/runtime fields."""
    stage = {
        "stage_id": f"S{idx:03d}",
        "stage_number": idx,
        "type": stage_def["type"],
        "name": stage_def["name"],
    }

    if stage_def.get("location") is not None:
        stage["location"] = stage_def["location"]
    if stage_def.get("distance_from_start") is not None:
        stage["distance_from_start"] = Decimal(str(stage_def["distance_from_start"]))
    if "self_check_in_allowed" in stage_def:
        stage["self_check_in_allowed"] = stage_def["self_check_in_allowed"]
    if "self_not_riding_allowed" in stage_def:
        stage["self_not_riding_allowed"] = stage_def["self_not_riding_allowed"]

    if stage_def["type"] != "PIT_STOP":
        return stage

    estimated_open_time = int(stage_def.get("estimated_open_time", idx * 90))
    pit_stop_duration = int(stage_def.get("pit_stop_duration", 45))
    stage["estimated_open_time"] = estimated_open_time
    stage["pit_stop_duration"] = pit_stop_duration

    if ride_status == "STARTED":
        stage["pit_stop_status"] = "OPEN"
        stage["opened_at"] = _offset_timestamp(
            base_date, flag_off_time, estimated_open_time
        )
    elif ride_status in ("COMPLETED", "CLOSED"):
        stage["pit_stop_status"] = "CLOSED"
        stage["opened_at"] = _offset_timestamp(
            base_date, flag_off_time, estimated_open_time
        )
        stage["closed_at"] = _offset_timestamp(
            base_date,
            flag_off_time,
            estimated_open_time + pit_stop_duration,
        )

    return stage


def _normalize_day_ride_configs(day_cfg):
    """Normalize day-level schedule config into per-ride definitions.

    Supported formats:
      - Legacy: day-level ride fields + rides_count
      - Refactored: explicit day.rides list with per-ride definitions
    """
    rides_cfg = day_cfg.get("rides")
    if rides_cfg is not None:
        if not isinstance(rides_cfg, list) or not rides_cfg:
            raise ValueError(
                f"Day {day_cfg.get('day', '?')}: 'rides' must be a non-empty list"
            )
        if "rides_count" in day_cfg and int(day_cfg["rides_count"]) != len(rides_cfg):
            raise ValueError(
                f"Day {day_cfg.get('day', '?')}: rides_count ({day_cfg['rides_count']}) "
                f"does not match rides list size ({len(rides_cfg)})"
            )
        return rides_cfg

    rides_count = int(day_cfg.get("rides_count", 1))
    if rides_count < 1:
        raise ValueError(
            f"Day {day_cfg.get('day', '?')}: rides_count must be at least 1"
        )
    return [{} for _ in range(rides_count)]


def build_rides(config):
    """
    Generate ride records from schedule configuration.

    Returns list of dicts with 'ride' (DynamoDB item) and 'day_config'
    (original YAML config for check-in generation).
    """
    rides_cfg = config["rides"]
    default_stages_cfg = rides_cfg["default_stages"]
    default_stage_count = int(rides_cfg.get("default_stage_count", 4))
    rides = []
    ride_counter = 1

    for day_cfg in config["rides"]["schedule"]:
        ride_defs = _normalize_day_ride_configs(day_cfg)
        rides_count = len(ride_defs)

        for ride_num, ride_cfg in enumerate(ride_defs, 1):
            ride_id = f"RIDE{ride_counter:03d}"
            status = ride_cfg.get("status", day_cfg.get("status", "PLANNED"))
            flag_off = ride_cfg.get(
                "flag_off_time", day_cfg.get("flag_off_time", "06:00")
            )

            # Build stages from day-level override or default, then apply
            # per-ride stage_count (includes START and FINISH).
            stage_templates = ride_cfg.get(
                "stages",
                day_cfg.get("stages", default_stages_cfg),
            )
            stage_count = int(
                ride_cfg.get(
                    "stage_count",
                    day_cfg.get("stage_count", default_stage_count),
                )
            )
            stages_cfg = _build_stages_for_ride(stage_templates, stage_count)
            stages_cfg = _apply_pit_stop_distances(
                stages_cfg,
                ride_cfg.get(
                    "pit_stop_distances_from_start",
                    day_cfg.get("pit_stop_distances_from_start"),
                ),
            )
            stages = []
            for idx, stage_def in enumerate(stages_cfg):
                stages.append(
                    _build_stage(stage_def, idx, day_cfg["date"], flag_off, status)
                )

            ride_name = ride_cfg.get(
                "name", day_cfg.get("name", f"Day {day_cfg['day']}")
            )
            if rides_count > 1 and "name" not in ride_cfg:
                ride_name = f"{ride_name} Ride {ride_num}"

            open_time = ride_cfg.get("open_time", day_cfg.get("open_time", flag_off))
            close_time = ride_cfg.get(
                "close_time",
                day_cfg.get("close_time", _derive_close_time(flag_off, stages_cfg)),
            )

            # Normalize and attach floats if defined at ride or day level.
            floats_cfg = ride_cfg.get("floats", day_cfg.get("floats"))
            if floats_cfg is not None:
                normalized_floats = []
                total_stages = len(stages_cfg)
                for f_idx, f in enumerate(floats_cfg):
                    if not isinstance(f, dict):
                        raise ValueError(
                            f"Day {day_cfg.get('day','?')}: floats[{f_idx}] must be a mapping"
                        )

                    # Accept multiple possible key namings from scenario files
                    if "floatNo" in f:
                        float_no = f["floatNo"]
                    elif "float_no" in f:
                        float_no = f["float_no"]
                    elif "float" in f:
                        float_no = f["float"]
                    else:
                        raise ValueError(
                            f"Day {day_cfg.get('day','?')}: floats[{f_idx}] missing float number key"
                        )

                    if "floatToStage" in f:
                        float_to_stage = f["floatToStage"]
                    elif "float_to_stage" in f:
                        float_to_stage = f["float_to_stage"]
                    elif "float_to" in f:
                        float_to_stage = f["float_to"]
                    elif "floatTo" in f:
                        float_to_stage = f["floatTo"]
                    else:
                        raise ValueError(
                            f"Day {day_cfg.get('day','?')}: floats[{f_idx}] missing float-to-stage key"
                        )

                    try:
                        float_no = int(float_no)
                        float_to_stage = int(float_to_stage)
                    except Exception as exc:
                        raise ValueError(
                            f"Day {day_cfg.get('day','?')}: floats[{f_idx}] float values must be integers ({exc})"
                        ) from exc

                    # Validate target stage is within allowed range (1..total_stages-1)
                    if (
                        total_stages < 2
                        or float_to_stage < 1
                        or float_to_stage >= total_stages
                    ):
                        raise ValueError(
                            f"Day {day_cfg.get('day','?')}: floats[{f_idx}] float_to_stage {float_to_stage} out of range for {total_stages} stages"
                        )

                    normalized_floats.append(
                        {
                            "float_no": float_no,
                            "float_to_stage": float_to_stage,
                        }
                    )
            else:
                normalized_floats = None

            ride = {
                "ride_id": ride_id,
                "date": day_cfg["date"],
                "ride_no": ride_num,
                "name": ride_name,
                "start_location": ride_cfg.get(
                    "start_location", day_cfg.get("start_location", "Start")
                ),
                "finish_location": ride_cfg.get(
                    "finish_location", day_cfg.get("finish_location", "Finish")
                ),
                "total_distance": Decimal(
                    str(ride_cfg.get("distance", day_cfg.get("distance", 100)))
                ),
                "flag_off_time": flag_off,
                "open_time": open_time,
                "close_time": close_time,
                "status": status,
                "stages": stages,
                # Attach floats only when defined in config
                **(
                    {"floats": normalized_floats}
                    if normalized_floats is not None
                    else {}
                ),
                "created_at": "2026-02-01T00:00:00Z",
                "updated_at": "2026-02-01T00:00:00Z",
            }
            for setting in ("self_check_in_allowed", "self_quit_riding_allowed"):
                value = ride_cfg.get(
                    setting, day_cfg.get(setting, rides_cfg.get(setting))
                )
                if value is not None:
                    ride[setting] = value

            if status in ("COMPLETED", "CLOSED"):
                ride["started_at"] = f"{day_cfg['date']}T{flag_off}:00Z"
                ride["completed_at"] = f"{day_cfg['date']}T18:00:00Z"
            elif status == "STARTED":
                ride["started_at"] = f"{day_cfg['date']}T{flag_off}:00Z"

            checkin_cfg = ride_cfg.get("checkins", day_cfg.get("checkins"))
            rides.append(
                {
                    "ride": ride,
                    "day_config": day_cfg,
                    "ride_config": ride_cfg,
                    "checkin_cfg": checkin_cfg,
                }
            )

            ride_counter += 1

    return rides


def apply_rider_exits(rides_data, tour_riders, rng):
    """
    Apply `rider_exit` directives from ride/day configs.

    For each ride in `rides_data`, if the ride or its day config has a
    `rider_exit` value > 0, select that many currently-REGISTERED riders
    from `tour_riders`, mark them with status 'EXITED' and set
    `exited_at` to the ride's start timestamp (date + flag_off_time).

    Modifies `tour_riders` in-place and returns a list of exited rider_ids.
    """
    exited = []

    for rd in rides_data:
        ride = rd.get("ride", {})
        day_cfg = rd.get("day_config", {})
        ride_cfg = rd.get("ride_config", {}) or {}

        # rider_exit may be specified at ride or day level
        raw_exit = ride_cfg.get("rider_exit", day_cfg.get("rider_exit"))
        if raw_exit is None:
            continue

        try:
            exit_count = int(raw_exit)
        except ValueError:
            logger.warning(
                "  Invalid rider_exit value '%s' for %s", raw_exit, ride.get("ride_id")
            )
            continue

        if exit_count <= 0:
            continue

        # Select from currently registered riders only
        registered = [r for r in tour_riders if r.get("status") == "REGISTERED"]
        if not registered:
            logger.warning(
                "  No REGISTERED riders available to exit for %s", ride.get("ride_id")
            )
            continue

        if exit_count > len(registered):
            logger.warning(
                "  rider_exit %s > available REGISTERED riders %s; reducing",
                exit_count,
                len(registered),
            )
            exit_count = len(registered)

        rng.shuffle(registered)
        to_exit = registered[:exit_count]

        # Use ride start timestamp (YYYY-MM-DDTHH:MM:00Z)
        start_ts = (
            ride.get("started_at")
            or f"{ride.get('date')}T{ride.get('flag_off_time')}:00Z"
        )

        for r in to_exit:
            r["status"] = "EXITED"
            r["exited_at"] = start_ts
            exited.append(r["rider_id"])

        logger.info(
            "  Marked %s rider(s) as EXITED at %s for %s",
            len(to_exit),
            start_ts,
            ride.get("ride_id"),
        )

    return exited


def _parse_flag_off(flag_off_time):
    """Parse HH:MM flag-off time into (hour, minute)."""
    parts = flag_off_time.split(":")
    return int(parts[0]), int(parts[1])


def _make_timestamp(base_date, stage_index, rng, flag_h=6, flag_m=0):
    """
    Generate a realistic check-in timestamp for a given stage.

    Timestamps are offset from flag-off time based on stage position:
    - START:  -30 to 0 min (pre-start assembly)
    - PS1:    +60 to +120 min
    - PS2:    +150 to +240 min
    - FINISH: +270 to +420 min
    """
    offsets = {
        0: (-30, 0),
        1: (60, 120),
        2: (150, 240),
        3: (270, 420),
    }
    offset = offsets.get(stage_index, (60 * stage_index, 60 * stage_index + 60))

    total_min = flag_h * 60 + flag_m + rng.randint(offset[0], offset[1])
    hour = max(0, total_min) // 60
    minute = max(0, total_min) % 60
    second = rng.randint(0, 59)

    return f"{base_date}T{hour:02d}:{minute:02d}:{second:02d}Z"


def _make_quit_timestamp(base_date, stage_index, rng, flag_h=6, flag_m=0):
    """
    Generate a quit check-in timestamp slightly after the normal
    check-in window for the stage.
    """
    quit_offsets = {0: (15, 45), 1: (130, 160), 2: (250, 280), 3: (430, 460)}
    offset = quit_offsets.get(
        stage_index, (60 * stage_index + 30, 60 * stage_index + 60)
    )

    total_min = flag_h * 60 + flag_m + rng.randint(offset[0], offset[1])
    hour = max(0, total_min) // 60
    minute = max(0, total_min) % 60
    second = rng.randint(0, 59)

    return f"{base_date}T{hour:02d}:{minute:02d}:{second:02d}Z"


def _checkin_record(ride_id, rider_id, stage, timestamp, **overrides):
    """Build a single check-in record dict."""
    if stage:
        stage_token = f"{stage['stage_number']:03d}"
        stage_number = stage["stage_number"]
        stage_id = stage["stage_id"]
    else:
        stage_token = "000"
        stage_number = None
        stage_id = None

    record = {
        "ride_id": ride_id,
        "check_in_id": f"{rider_id}#{stage_token}#{timestamp}",
        "rider_id": rider_id,
        "timestamp": timestamp,
        "checked_in_by": "system",
        "method": "QR_SCAN",
        "is_not_riding": False,
        "is_quit_riding": False,
        "is_manual_entry": False,
        "status": "CHECKED_IN",
        "created_at": timestamp,
    }
    if stage_number is not None:
        record["stage_number"] = stage_number
    if stage_id is not None:
        record["stage_id"] = stage_id

    record.update(overrides)
    return record


def generate_checkins(
    rides_data,
    tour_riders,
    rng,
    include_today_checkins=False,
    today_checkins_only=False,
    today_iso_date=None,
):
    """
    Generate check-in records based on per-ride check-in configurations.

    Processes each ride's checkins config to create NOT_RIDING, QUIT_RIDING,
    CHECKED_IN (finished), and in-progress check-in records.
    """

    all_checkins = []
    skipped_today_rides = 0
    skipped_non_today_rides = 0

    # Helper to check if a rider is active for a given ride.
    def _rider_active_for_ride(rider, ride):
        # Non-exited riders are active
        if rider.get("status") != "EXITED":
            return True
        exited_ts = rider.get("exited_at")
        if not exited_ts:
            return False
        # Ride start timestamp (use started_at if present, otherwise derive)
        ride_start = (
            ride.get("started_at")
            or f"{ride.get('date')}T{ride.get('flag_off_time')}:00Z"
        )
        # Exclude rider if they exited at or before ride start
        return exited_ts > ride_start

    if today_iso_date is None:
        today_iso_date = date.today().isoformat()

    logger.debug("*** Check in created: %s", len(all_checkins))

    for ride_data in rides_data:
        ride = ride_data["ride"]
        checkin_cfg = ride_data.get("checkin_cfg")
        is_today_ride = ride.get("date") == today_iso_date

        if today_checkins_only and not is_today_ride:
            skipped_non_today_rides += 1
            continue

        if not include_today_checkins and is_today_ride:
            skipped_today_rides += 1
            continue

        if not checkin_cfg:
            continue

        logger.debug(
            "----------------------------------------------------------------------"
        )

        ride_id = ride["ride_id"]
        stages = ride["stages"]
        base_date = ride["date"]
        flag_h, flag_m = _parse_flag_off(ride.get("flag_off_time", "06:00"))

        # Map stage names to indices
        stage_name_to_idx = {s["name"]: idx for idx, s in enumerate(stages)}

        # Build per-ride available rider list excluding those who exited
        active_rider_ids = [
            r["rider_id"] for r in tour_riders if _rider_active_for_ride(r, ride)
        ]
        available = list(active_rider_ids)
        rng.shuffle(available)

        logger.debug(
            " Available riders before check-in assignment for %s: %s",
            ride_id,
            len(available),
        )
        # --- Not Riding ---
        nr_count = checkin_cfg.get("not_riding", 0)
        nr_riders = available[:nr_count]
        available = available[nr_count:]

        for rid in nr_riders:
            ts = _make_timestamp(base_date, 0, rng, flag_h, flag_m)
            all_checkins.append(
                _checkin_record(
                    ride_id,
                    rid,
                    None,
                    ts,
                    method="MANUAL",
                    is_not_riding=True,
                    is_manual_entry=True,
                    status="NOT_RIDING",
                )
            )

        logger.debug(
            " Available riders after NOT_RIDING assignment: %s", len(available)
        )
        logger.debug("*** Check in created: %s", len(all_checkins))

        # --- Quit Riding ---
        for quit_cfg in checkin_cfg.get("quit", []):
            stage_name = quit_cfg["after_stage"]
            quit_count = quit_cfg["count"]
            quit_stage_idx = stage_name_to_idx[stage_name]

            quit_riders = available[:quit_count]
            available = available[quit_count:]

            for rid in quit_riders:
                # Normal check-ins at all stages up to and including quit stage
                for s_idx in range(quit_stage_idx + 1):
                    ts = _make_timestamp(base_date, s_idx, rng, flag_h, flag_m)
                    all_checkins.append(
                        _checkin_record(
                            ride_id,
                            rid,
                            stages[s_idx],
                            ts,
                        )
                    )

                # Quit check-in at the quit stage (later timestamp)
                quit_ts = _make_quit_timestamp(
                    base_date, quit_stage_idx, rng, flag_h, flag_m
                )
                all_checkins.append(
                    _checkin_record(
                        ride_id,
                        rid,
                        None,
                        quit_ts,
                        method="MANUAL",
                        is_quit_riding=True,
                        is_manual_entry=True,
                        status="QUIT_RIDING",
                    )
                )

        logger.debug(
            " Available riders after QUIT_RIDING assignment: %s", len(available)
        )
        logger.debug("*** Check in created: %s", len(all_checkins))

        # --- Finished Riding ---
        finished_cfg = checkin_cfg.get("finished", 0)
        if finished_cfg == "all_remaining":
            finished_count = len(available)
        else:
            finished_count = int(finished_cfg)

        finished_riders = available[:finished_count]
        available = available[finished_count:]

        for rid in finished_riders:
            for s_idx, stage in enumerate(stages):
                ts = _make_timestamp(base_date, s_idx, rng, flag_h, flag_m)
                all_checkins.append(
                    _checkin_record(
                        ride_id,
                        rid,
                        stage,
                        ts,
                    )
                )

        logger.debug(" Available riders after FINISHED assignment: %s", len(available))
        logger.debug("*** Check in created: %s", len(all_checkins))

        temp_checkin_count_last = len(all_checkins)

        # --- In Progress (only for STARTED rides) ---
        in_progress_cfg = checkin_cfg.get("in_progress")
        if in_progress_cfg:
            for stage_name, count in in_progress_cfg.items():
                target_idx = stage_name_to_idx[stage_name]

                logger.debug(
                    "  Generating %s in-progress riders for %s up to stage '%s'",
                    count,
                    ride_id,
                    stage_name,
                )
                logger.debug(
                    "    Available riders before assignment: %s", len(available)
                )

                ip_riders = available[:count]
                available = available[count:]

                logger.debug(
                    "    Assigned %s in-progress riders, %s remaining unassigned",
                    len(ip_riders),
                    len(available),
                )

                for rid in ip_riders:
                    # Checked in at all stages up to and including target
                    for s_idx in range(target_idx + 1):
                        ts = _make_timestamp(base_date, s_idx, rng, flag_h, flag_m)
                        all_checkins.append(
                            _checkin_record(
                                ride_id,
                                rid,
                                stages[s_idx],
                                ts,
                            )
                        )
                temp_checkin_count = len(all_checkins)
                logger.debug(
                    "*** Check in created: %s (added %s)",
                    temp_checkin_count,
                    temp_checkin_count - temp_checkin_count_last,
                )
                temp_checkin_count_last = temp_checkin_count

        logger.debug(
            " Available riders after IN_PROGRESS assignment for %s: %s",
            ride_id,
            len(available),
        )

        # Log 10 random check-in entries (debug only).
        # Guarded because rng.sample() would otherwise consume random state
        # (and change generated data) even when debug logging is disabled.
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "===================================================================================="
            )
            for sample_checkin in rng.sample(all_checkins, min(10, len(all_checkins))):
                logger.debug("  Sample Check-in: %s", sample_checkin)
            logger.debug(
                "===================================================================================="
            )

        if available:
            logger.warning("  %s riders unassigned for %s", len(available), ride_id)

    if skipped_today_rides:
        logger.info(
            "Skipped check-in generation for %s today ride(s) on %s (use "
            "--include-today-checkins to include).",
            skipped_today_rides,
            today_iso_date,
        )

    if today_checkins_only and skipped_non_today_rides:
        logger.info(
            "Generated check-ins only for rides on %s; skipped %s non-today ride(s).",
            today_iso_date,
            skipped_non_today_rides,
        )

    return all_checkins


def _stage_to_dynamodb(stage):
    """Convert snake_case stage attributes to DynamoDB table attribute names."""
    item = {
        "stageId": stage["stage_id"],
        "stageNumber": stage["stage_number"],
        "type": stage["type"],
        "name": stage["name"],
    }
    if stage.get("location") is not None:
        item["location"] = stage["location"]
    if stage.get("distance_from_start") is not None:
        item["distanceFromStart"] = stage["distance_from_start"]
    if "self_check_in_allowed" in stage:
        item["selfCheckInAllowed"] = stage["self_check_in_allowed"]
    if "self_not_riding_allowed" in stage:
        item["selfNotRidingAllowed"] = stage["self_not_riding_allowed"]
    if stage.get("estimated_open_time") is not None:
        item["estimatedOpenTime"] = stage["estimated_open_time"]
    if stage.get("pit_stop_duration") is not None:
        item["pitStopDuration"] = stage["pit_stop_duration"]
    if stage.get("pit_stop_status") is not None:
        item["pitStopStatus"] = stage["pit_stop_status"]
    if stage.get("opened_at") is not None:
        item["openedAt"] = stage["opened_at"]
    if stage.get("closed_at") is not None:
        item["closedAt"] = stage["closed_at"]
    return item


def _tour_rider_to_dynamodb(item):
    """Convert snake_case TourRider attributes to DynamoDB table attribute names."""
    tour_rider = {
        "riderId": item["rider_id"],
        "profileId": item["profile_id"],
        "status": item["status"],
        "qrCodeData": item["qr_code_data"],
        "registeredAt": item["registered_at"],
        "createdAt": item["created_at"],
        "updatedAt": item["updated_at"],
    }
    if item.get("exited_at") is not None:
        tour_rider["exitedAt"] = item["exited_at"]
    return tour_rider


def _ride_to_dynamodb(item):
    """Convert snake_case Ride attributes to DynamoDB table attribute names."""
    ride = {
        "rideId": item["ride_id"],
        "date": item["date"],
        "rideNo": item["ride_no"],
        "name": item["name"],
        "startLocation": item["start_location"],
        "finishLocation": item["finish_location"],
        "totalDistance": item["total_distance"],
        "flagOffTime": item["flag_off_time"],
        "openTime": item["open_time"],
        "closeTime": item["close_time"],
        "status": item["status"],
        "stages": [_stage_to_dynamodb(s) for s in item["stages"]],
    }
    # Convert floats, if present, from generator snake_case to API field names
    if item.get("floats") is not None:
        ride["floats"] = [
            {
                "floatNo": f.get("float_no"),
                "floatToStage": f.get("float_to_stage"),
            }
            for f in item["floats"]
        ]
    ride["createdAt"] = item["created_at"]
    ride["updatedAt"] = item["updated_at"]
    if "self_check_in_allowed" in item:
        ride["selfCheckInAllowed"] = item["self_check_in_allowed"]
    if "self_quit_riding_allowed" in item:
        ride["selfQuitRidingAllowed"] = item["self_quit_riding_allowed"]

    if item.get("started_at"):
        ride["startedAt"] = item["started_at"]
    if item.get("completed_at"):
        ride["completedAt"] = item["completed_at"]
    if item.get("closed_at"):
        ride["closedAt"] = item["closed_at"]
    return ride


def _checkin_to_dynamodb(item):
    """Convert snake_case CheckIn attributes to DynamoDB table attribute names."""
    checkin = {
        "rideId": item["ride_id"],
        "checkInId": item["check_in_id"],
        "riderId": item["rider_id"],
        "timestamp": item["timestamp"],
        "checkedInBy": item["checked_in_by"],
        "method": item["method"],
        "isNotRiding": item["is_not_riding"],
        "isQuitRiding": item["is_quit_riding"],
        "isManualEntry": item["is_manual_entry"],
        "status": item["status"],
        "createdAt": item["created_at"],
    }
    if item.get("stage_number") is not None:
        checkin["stageNumber"] = item["stage_number"]
    if item.get("stage_id") is not None:
        checkin["stageId"] = item["stage_id"]
    return checkin


def to_dynamodb_items(table_type, items):
    """Convert generated snake_case items to DynamoDB table attribute names."""
    if table_type == "TourRider":
        return [_tour_rider_to_dynamodb(i) for i in items]
    if table_type == "Ride":
        return [_ride_to_dynamodb(i) for i in items]
    if table_type == "CheckIn":
        return [_checkin_to_dynamodb(i) for i in items]
    raise ValueError(f"Unsupported table type: {table_type}")


# ============================================================================
# DynamoDB OPERATIONS — WRITE
# ============================================================================


def clean_table(table):
    """Delete all items from a DynamoDB table."""
    table.load()
    key_attrs = [k["AttributeName"] for k in table.key_schema]

    deleted = 0
    response = table.scan(ProjectionExpression=", ".join(key_attrs))

    with table.batch_writer() as batch:
        for item in response.get("Items", []):
            key = {k: item[k] for k in key_attrs}
            batch.delete_item(Key=key)
            deleted += 1

        while "LastEvaluatedKey" in response:
            response = table.scan(
                ProjectionExpression=", ".join(key_attrs),
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            for item in response.get("Items", []):
                key = {k: item[k] for k in key_attrs}
                batch.delete_item(Key=key)
                deleted += 1

    return deleted


def clean_tour_data(dynamodb, stack_name, tour_id):
    """Clean all data from tour-specific tables (not shared tables)."""
    table_types = ["TourRider", "Ride", "CheckIn"]

    for table_type in table_types:
        table_name = build_table_name(stack_name, table_type, tour_id=tour_id)
        try:
            table = get_table(dynamodb, stack_name, table_type, tour_id=tour_id)
            deleted = clean_table(table)
            logger.info("  Cleaned %s: %s items deleted", table_name, deleted)
        except ClientError as e:
            if e.response["Error"]["Code"] == "ResourceNotFoundException":
                logger.info("  Skipped %s: table not found", table_name)
            else:
                raise


def update_tour_status(
    dynamodb, stack_name, tour_id, status, self_quit_riding_allowed=None
):
    """Update simulation-controlled tour fields in TourMaster."""
    table = get_table(dynamodb, stack_name, "TourMaster")

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    update_expression = "SET #status = :status, updatedAt = :now"
    expression_names = {"#status": "status"}
    expression_values = {":status": status, ":now": now}
    if self_quit_riding_allowed is not None:
        update_expression += ", selfQuitRidingAllowed = :selfQuitRidingAllowed"
        expression_values[":selfQuitRidingAllowed"] = self_quit_riding_allowed

    table.update_item(
        Key={"tourId": tour_id},
        UpdateExpression=update_expression,
        ExpressionAttributeNames=expression_names,
        ExpressionAttributeValues=expression_values,
    )


# ============================================================================
# VALIDATION
# ============================================================================


def resolve_schedule_dates(config, anchor_today=None):
    """
    Resolve missing schedule dates dynamically.

    Supported strategy:
    rides.date_strategy.mode = ride_number_anchor
      - anchor_ride_number: ride/day number to map to anchor date
      - anchor_date: "today" (default) or explicit YYYY-MM-DD
    """
    rides_cfg = config.get("rides", {})
    strategy = rides_cfg.get("date_strategy")
    schedule = rides_cfg.get("schedule", [])

    if not strategy:
        return

    mode = strategy.get("mode", "ride_number_anchor")
    if mode not in ("ride_number_anchor", "historical"):
        raise ValueError(f"Unsupported date strategy mode: {mode}")

    if mode == "ride_number_anchor":
        anchor_ride = int(strategy.get("anchor_ride_number", 3))
        anchor_date_cfg = strategy.get("anchor_date", "today")

        if anchor_today is None:
            anchor_today = date.today()

        if isinstance(anchor_date_cfg, str) and anchor_date_cfg.lower() == "today":
            anchor_dt = anchor_today
        else:
            anchor_dt = date.fromisoformat(str(anchor_date_cfg))

        logger.info("Resolving dynamic schedule dates...")
        logger.info(
            "  Strategy: ride_number_anchor (ride %s -> %s)",
            anchor_ride,
            anchor_dt.isoformat(),
        )

        for idx, day_cfg in enumerate(schedule, 1):
            ride_day_number = int(day_cfg.get("day", idx))
            resolved = anchor_dt + timedelta(days=ride_day_number - anchor_ride)
            day_cfg["date"] = resolved.isoformat()

    if mode == "historical":
        # Just use the explicit dates in the schedule; no dynamic resolution needed.
        logger.info("Using historical schedule dates...")
        hist_start_date = strategy.get("start_date")
        if hist_start_date:
            hist_start_dt = date.fromisoformat(str(hist_start_date))
            logger.info("  Historical start date: %s", hist_start_dt.isoformat())
        else:
            logger.warning(
                "  Fatal: start_date not provided; using explicit schedule dates"
            )
            exit(1)

        for idx, day_cfg in enumerate(schedule, 1):
            ride_day_number = int(day_cfg.get("day", idx))
            resolved = hist_start_dt + timedelta(days=ride_day_number - 1)
            day_cfg["date"] = resolved.isoformat()


def resolve_schedule_statuses(config, include_today_checkins=False):
    """
    Resolve schedule status from date strategy anchor ride.

        Rules:
            - day < anchor_ride_number: CLOSED
            - day == anchor_ride_number: STARTED when include_today_checkins is true,
                otherwise PLANNED
            - day > anchor_ride_number: PLANNED
    """
    rides_cfg = config.get("rides", {})
    strategy = rides_cfg.get("date_strategy") or {}
    schedule = rides_cfg.get("schedule", [])

    strategy_mode = strategy.get("mode")
    if strategy_mode == "ride_number_anchor":
        anchor_ride = int(strategy.get("anchor_ride_number", 3))
        logger.info(" Anchor Ride Number mode is used")
        logger.info("Resolving schedule statuses from anchor ride...")

        today_status = "STARTED" if include_today_checkins else "PLANNED"
        logger.info("  Status strategy: ride %s is %s", anchor_ride, today_status)
    elif strategy_mode == "historical":
        logger.info(" Resolving schedule statuses from historical dates...")

    for idx, day_cfg in enumerate(schedule, 1):
        ride_day_number = int(day_cfg.get("day", idx))
        if strategy_mode == "historical" or ride_day_number < anchor_ride:
            day_cfg["status"] = "CLOSED"
        elif ride_day_number == anchor_ride:
            day_cfg["status"] = "STARTED" if include_today_checkins else "PLANNED"
        else:
            day_cfg["status"] = "PLANNED"

        for ride_cfg in _normalize_day_ride_configs(day_cfg):
            ride_cfg["status"] = day_cfg["status"]


def validate_schedule_dates(config):
    """Ensure all schedule entries have valid ISO dates before generation."""
    for idx, day_cfg in enumerate(config.get("rides", {}).get("schedule", []), 1):
        if "date" not in day_cfg:
            raise ValueError(
                f"Missing date for schedule entry {idx}. "
                "Provide rides.date_strategy or explicit date values."
            )
        try:
            date.fromisoformat(str(day_cfg["date"]))
        except ValueError as exc:
            raise ValueError(
                f"Invalid date '{day_cfg['date']}' in schedule entry {idx}. "
                "Expected YYYY-MM-DD."
            ) from exc


def validate_status_configuration(config):
    """Reject explicit schedule statuses when dynamic strategy is configured."""
    strategy = config.get("rides", {}).get("date_strategy")
    if not strategy:
        return

    bad_entries = []
    for idx, day_cfg in enumerate(config.get("rides", {}).get("schedule", []), 1):
        if "status" in day_cfg:
            day = day_cfg.get("day", idx)
            bad_entries.append(str(day))
        for ride_idx, ride_cfg in enumerate(_normalize_day_ride_configs(day_cfg), 1):
            if "status" in ride_cfg:
                day = day_cfg.get("day", idx)
                bad_entries.append(f"{day}.ride{ride_idx}")

    if bad_entries:
        raise ValueError(
            "Schedule 'status' must not be set when rides.date_strategy is "
            "configured. Remove status from day entries: " + ", ".join(bad_entries)
        )


def validate_scenario(config):
    """Validate the scenario configuration and log warnings for issues."""
    rider_count = config["tour_riders"]["count"]
    errors = []

    for day_idx, day_cfg in enumerate(config["rides"]["schedule"], 1):
        day = day_cfg.get("day", day_idx)
        ride_defs = _normalize_day_ride_configs(day_cfg)

        for ride_idx, ride_cfg in enumerate(ride_defs, 1):
            checkin_cfg = ride_cfg.get("checkins", day_cfg.get("checkins"))
            if not checkin_cfg:
                continue

            nr = checkin_cfg.get("not_riding", 0)
            quit_total = sum(q["count"] for q in checkin_cfg.get("quit", []))

            finished_cfg = checkin_cfg.get("finished", 0)
            if finished_cfg == "all_remaining":
                finished = rider_count - nr - quit_total
            else:
                finished = int(finished_cfg)

            ip_total = sum(checkin_cfg.get("in_progress", {}).values())
            assigned = nr + quit_total + finished + ip_total
            expected = rider_count

            if finished_cfg != "all_remaining" and assigned != expected:
                errors.append(
                    f"Day {day} ride {ride_idx}: assigned {assigned} riders "
                    f"but tour has {expected} (NR:{nr} + Quit:{quit_total} + "
                    f"Finished:{finished} + InProgress:{ip_total})"
                )

    if errors:
        logger.warning("Scenario validation warnings:")
        for err in errors:
            logger.warning("  ⚠ %s", err)

    return len(errors) == 0


# ============================================================================
# SUMMARY
# ============================================================================


def print_summary(tour_riders, rides_data, checkins):
    """Log a formatted summary of generated data."""
    logger.info("%s", "─" * 60)
    logger.info("GENERATION SUMMARY")
    logger.info("%s", "─" * 60)
    logger.info("  Tour riders    : %s", len(tour_riders))
    logger.info("  Rides          : %s", len(rides_data))
    logger.info("  Check-ins      : %s", len(checkins))

    logger.info("  Per-ride breakdown:")
    for rd in rides_data:
        ride = rd["ride"]
        rc = [c for c in checkins if c["ride_id"] == ride["ride_id"]]
        nr = len([c for c in rc if c.get("is_not_riding")])
        qr = len([c for c in rc if c.get("is_quit_riding")])
        normal = len(rc) - nr - qr
        logger.info(
            "    %s %-20s %-10s | records: %4d  (NR:%s, Quit:%s, Normal:%s)",
            ride["ride_id"],
            ride["name"],
            ride["status"],
            len(rc),
            nr,
            qr,
            normal,
        )

    logger.info("%s", "─" * 60)


def sync_rider_sequence(dynamodb, stack_name, tour_id, rider_ids):
    """Keep ``TourMaster.riderSeq`` after seeded riders once the tour's ID format is locked.

    Before the first ID is issued the API seeds the counter from TourRider itself,
    so nothing is needed for an unlocked tour.
    """
    tour = fetch_tour(dynamodb, stack_name, tour_id) or {}
    locked = tour.get("idSequenceConfig") or {}
    rider_cfg = locked.get("RIDER")
    if not rider_cfg:
        return
    rider_cfg = {
        key: (int(v) if key != "prefix" else v) for key, v in rider_cfg.items()
    }
    numbers = [parse_sequence_number(rider_cfg, rider_id) for rider_id in rider_ids]
    numbers = [number for number in numbers if number is not None]
    if not numbers:
        return
    seq = max(numbers) - rider_cfg["startAt"] + 1
    if seq > int(tour.get("riderSeq") or 0):
        get_table(dynamodb, stack_name, "TourMaster").update_item(
            Key={"tourId": tour_id},
            UpdateExpression="SET riderSeq = :seq",
            ExpressionAttributeValues={":seq": seq},
        )
        logger.info("  riderSeq set to %s (continues after seeded riders)", seq)


def run_tour_data_scenario(args, config, stack_name, region, seed):
    """Execute the tour data generation scenario."""
    scenario = get_scenario_metadata(config)
    validate_tour_data_scenario(config)

    validate_status_configuration(config)
    resolve_schedule_dates(config)
    resolve_schedule_statuses(
        config,
        include_today_checkins=args.include_today_checkins,
    )
    validate_schedule_dates(config)

    tour_config = config["tour"]
    options = config.get("options", {})
    tour_id = tour_config["tour_id"]

    print_run_header(
        scenario.get("name", "Unnamed"),
        stack_name,
        seed,
        args.dry_run,
        extra_lines=[
            f"Tour     : {tour_id}",
            f"Include today's check-ins : {args.include_today_checkins}",
            f"Today's check-ins only    : {args.today_checkins_only}",
        ],
    )

    validate_scenario(config)

    _, dynamodb = create_dynamodb_session(region)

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

    logger.info("Fetching rider profiles from RiderProfile...")
    # profiles = fetch_rider_profiles(dynamodb, stack_name)
    profiles = fetch_eligible_rider_profiles(
        dynamodb, stack_name, config, select_path="tour_riders"
    )

    if not profiles:
        logger.error(
            "  No profiles found in %s", build_table_name(stack_name, "RiderProfile")
        )
        sys.exit(1)
    logger.info("  Found %s profiles", len(profiles))

    rider_count = config["tour_riders"]["count"]
    if rider_count > len(profiles):
        logger.error(
            "  Scenario requests %s riders but only %s profiles available",
            rider_count,
            len(profiles),
        )
        sys.exit(1)

    effective_clean_before_load = (
        options.get("clean_before_load") and not args.today_checkins_only
    )

    if (
        args.clean or args.clean_only or effective_clean_before_load
    ) and not args.dry_run:
        logger.info("Cleaning existing tour data...")
        clean_tour_data(dynamodb, stack_name, tour_id)

        if args.clean_only:
            logger.info("Clean complete.")
            return

    rng = random.Random(seed)

    logger.info("Selecting tour riders from existing profiles...")
    tour_riders = select_tour_riders(profiles, rider_count, rng)
    logger.info("  Selected %s riders (R1-R%s)", len(tour_riders), len(tour_riders))

    logger.info("Building rides...")
    rides_data = build_rides(config)
    rides = [rd["ride"] for rd in rides_data]
    logger.info("  Built %s rides", len(rides))
    # Apply any rider exit directives from the schedule (mark TourRider items)
    exited = apply_rider_exits(rides_data, tour_riders, rng)
    if exited:
        logger.info("  Exited riders: %s", len(exited))

    logger.info("Generating check-ins...")
    checkins = generate_checkins(
        rides_data,
        tour_riders,
        rng,
        include_today_checkins=args.include_today_checkins,
        today_checkins_only=args.today_checkins_only,
    )
    logger.info("  Generated %s check-in records", len(checkins))

    if args.dry_run:
        logger.info("Writing JSON files to %s/", args.output_dir)
        if not args.today_checkins_only:
            write_json(tour_riders, os.path.join(args.output_dir, "tour_riders.json"))
            write_json(rides, os.path.join(args.output_dir, "rides.json"))
        write_json(checkins, os.path.join(args.output_dir, "checkins.json"))
    else:
        logger.info("Loading data to DynamoDB...")

        ddb_checkins = to_dynamodb_items("CheckIn", checkins)

        if not args.today_checkins_only:
            ddb_tour_riders = to_dynamodb_items("TourRider", tour_riders)
            ddb_rides = to_dynamodb_items("Ride", rides)

            table_name = build_table_name(stack_name, "TourRider", tour_id=tour_id)
            logger.info(
                "  Loading %s tour riders to %s...", len(tour_riders), table_name
            )
            loaded, failed = load_to_dynamodb(dynamodb, table_name, ddb_tour_riders)
            logger.info("    Loaded: %s, Failed: %s", loaded, failed)
            sync_rider_sequence(
                dynamodb,
                stack_name,
                tour_id,
                [item["riderId"] for item in ddb_tour_riders],
            )

            table_name = build_table_name(stack_name, "Ride", tour_id=tour_id)
            logger.info("  Loading %s rides to %s...", len(rides), table_name)
            loaded, failed = load_to_dynamodb(dynamodb, table_name, ddb_rides)
            logger.info("    Loaded: %s, Failed: %s", loaded, failed)
        else:
            logger.info("  Skipping TourRider and Ride writes (--today-checkins-only)")

        table_name = build_table_name(stack_name, "CheckIn", tour_id=tour_id)
        logger.info("  Loading %s check-ins to %s...", len(checkins), table_name)
        loaded, failed = load_to_dynamodb(dynamodb, table_name, ddb_checkins)
        logger.info("    Loaded: %s, Failed: %s", loaded, failed)

        if options.get("update_tour_status", True):
            target_status = tour_config.get("target_status")
            if target_status:
                logger.info("  Updating tour status to %s...", target_status)
                update_tour_status(
                    dynamodb,
                    stack_name,
                    tour_id,
                    target_status,
                    tour_config.get("self_quit_riding_allowed"),
                )
                logger.info("    Done")

    print_summary(tour_riders, rides_data, checkins)
    logger.info("Data generation complete!")
