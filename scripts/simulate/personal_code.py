"""``personal_code_update``: personal codes of existing rider profiles."""

import os
import random
import sys
from datetime import datetime, timezone

from botocore.exceptions import ClientError
from boto3.dynamodb.conditions import Attr

from sim_common import (
    SCENARIO_TYPE_PERSONAL_CODE,
    create_dynamodb_session,
    fetch_table_items,
    get_scenario_metadata,
    get_scenario_type,
    get_table,
    logger,
    print_run_header,
    require_mapping,
    resolve_selection_filter,
    resolve_selection_limit,
    validate_scenario_contract,
    write_json,
)


def validate_personal_code_scenario(config):
    """Validate the personal-code loading scenario structure."""
    validate_scenario_contract(config)

    errors = []
    target = require_mapping(config, "target", "config")
    payload = require_mapping(config, "payload", "config")
    selection = require_mapping(config, "selection", "config")
    filter_config = require_mapping(selection, "filter", "selection")

    if get_scenario_type(config) != SCENARIO_TYPE_PERSONAL_CODE:
        errors.append(f"scenario.type must be '{SCENARIO_TYPE_PERSONAL_CODE}'")
    if target.get("table_name") != "RiderProfile":
        errors.append("target.table_name must be 'RiderProfile'")
    if target.get("attribute_name") != "personalCode":
        errors.append("target.attribute_name must be 'personalCode'")

    if filter_config.get("type") != "attribute_not_exists":
        errors.append("selection.filter.type must be 'attribute_not_exists'")
    if filter_config.get("attribute") != "personalCode":
        errors.append("selection.filter.attribute must be 'personalCode'")

    personal_codes = payload.get("personal_codes")
    if not isinstance(personal_codes, list) or not personal_codes:
        errors.append("payload.personal_codes must be a non-empty list")

    limit_config = selection.get("limit")
    if limit_config is not None:
        try:
            resolve_selection_limit(limit_config, config)
        except ValueError as exc:
            errors.append(str(exc))

    try:
        resolve_selection_filter(filter_config)
    except ValueError as exc:
        errors.append(str(exc))

    if errors:
        raise ValueError("Invalid personal code scenario: " + "; ".join(errors))


def _normalize_personal_codes(config):
    """Return the usable personal codes after removing ignored entries."""
    ignored = {
        str(code).strip().upper()
        for code in config.get("payload", {}).get("ignored_personal_codes", [])
        if str(code).strip()
    }

    usable = []
    for code in config.get("payload", {}).get("personal_codes", []):
        normalized = str(code).strip().upper()
        if not normalized or normalized in ignored:
            continue
        usable.append(normalized)

    seen = set()
    duplicates = []
    for code in usable:
        if code in seen:
            duplicates.append(code)
        seen.add(code)

    if duplicates:
        raise ValueError(
            "personal_codes contains duplicate values after normalization: "
            + ", ".join(sorted(set(duplicates)))
        )

    return usable, sorted(ignored)


def assign_personal_codes(dynamodb, stack_name, config, rng, dry_run=False):
    """Randomly assign personal codes to eligible RiderProfile items."""
    validate_personal_code_scenario(config)

    target = config["target"]
    selection = config["selection"]
    attribute_name = target["attribute_name"]
    usable_codes, ignored_codes = _normalize_personal_codes(config)
    expected_selection_size = resolve_selection_limit(selection.get("limit"), config)

    logger.info("Fetching rider profiles from RiderProfile...")
    eligible_profiles = fetch_table_items(
        dynamodb,
        stack_name,
        target["table_name"],
        filter_expression=resolve_selection_filter(selection.get("filter")),
    )
    logger.info(
        "  Found %s eligible profiles without %s",
        len(eligible_profiles),
        attribute_name,
    )

    if expected_selection_size is not None and expected_selection_size != len(
        usable_codes
    ):
        raise ValueError(
            "selection.limit resolved to a different size than the usable payload set"
        )

    if len(usable_codes) > len(eligible_profiles):
        raise ValueError(
            f"Scenario needs {len(usable_codes)} eligible riders but only "
            f"{len(eligible_profiles)} profiles are available without {attribute_name}"
        )

    selected_profiles = rng.sample(eligible_profiles, len(usable_codes))
    assignments = [
        {
            "profileId": profile["profileId"],
            "name": profile.get("name"),
            attribute_name: code,
        }
        for profile, code in zip(selected_profiles, usable_codes)
    ]

    logger.info("  Loaded %s personal codes", len(usable_codes))
    if ignored_codes:
        logger.info("  Ignored %s pre-loaded code(s)", len(ignored_codes))

    if dry_run:
        return assignments

    table = get_table(dynamodb, stack_name, target["table_name"])
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    loaded = 0
    failed = 0
    for assignment in assignments:
        try:
            table.update_item(
                Key={"profileId": assignment["profileId"]},
                UpdateExpression="SET personalCode = :code, updatedAt = :now",
                ConditionExpression=Attr("personalCode").not_exists(),
                ExpressionAttributeValues={
                    ":code": assignment["personalCode"],
                    ":now": now,
                },
            )
            loaded += 1
        except ClientError as e:
            failed += 1
            logger.warning(
                "  Failed to update %s (%s): %s",
                assignment["profileId"],
                assignment.get("name"),
                e.response["Error"]["Message"],
            )

    logger.info("  Updated %s rider profile(s), Failed: %s", loaded, failed)

    if failed:
        raise RuntimeError("One or more RiderProfile updates failed")

    return assignments


def run_personal_code_scenario(args, config, stack_name, region, seed):
    """Execute the shared-table personal code update scenario."""
    scenario = get_scenario_metadata(config)
    validate_personal_code_scenario(config)
    if args.clean_only:
        logger.error(
            "--clean-only is not supported for personal_code_update: "
            "there is nothing to clean"
        )
        sys.exit(1)

    print_run_header(
        scenario.get("name", "Unnamed"),
        stack_name,
        seed,
        args.dry_run,
    )

    _, dynamodb = create_dynamodb_session(region)
    rng = random.Random(seed)

    assignments = assign_personal_codes(
        dynamodb,
        stack_name,
        config,
        rng,
        dry_run=args.dry_run,
    )

    if args.dry_run:
        output_file = os.path.join(args.output_dir, "personal_code_updates.json")
        logger.info("Writing JSON file to %s", output_file)
        write_json(assignments, output_file)
    else:
        logger.info("Personal code loading complete.")

    logger.info("Assigned %s personal code(s).", len(assignments))
