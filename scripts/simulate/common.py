"""Shared helpers of the simulation scenarios: logging, scenario contract,
DynamoDB reads and writes and JSON output."""

import json
import logging
import os
import re
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError
from boto3.dynamodb.conditions import Attr

SCENARIO_TYPE_TOUR_DATA = "tour_data_generation"
SCENARIO_TYPE_PERSONAL_CODE = "personal_code_update"
SCENARIO_TYPE_EVENT_DATA = "event_data_generation"
SCENARIO_TYPE_TOUR_REGISTRATION = "tour_registration_generation"
SCENARIO_MODE_CREATE = "create"
SCENARIO_MODE_UPDATE = "update"


logger = logging.getLogger(__name__)


# ============================================================================
# SCENARIO AND DYNAMODB HELPERS
# ============================================================================


def configure_logging(debug_enabled=False):
    """Configure console-only logging for the script.

    Args:
        debug_enabled: When True this script's logger level is DEBUG,
            otherwise INFO. Third-party loggers (boto3/botocore) stay at the
            default WARNING level so debug output is not flooded by the SDK.
    """
    logging.basicConfig(
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    logger.setLevel(logging.DEBUG if debug_enabled else logging.INFO)


def require_mapping(container, key, context):
    """Return a required mapping from a parent container."""
    value = container.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"{context}.{key} must be a mapping")
    return value


def require_list(container, key, context):
    """Return a required non-empty list from a parent container."""
    value = container.get(key)
    if not isinstance(value, list) or not value:
        raise ValueError(f"{context}.{key} must be a non-empty list")
    return value


def validate_allowed_value(value, allowed_values, label):
    """Validate that a value is one of the supported options."""
    if value not in allowed_values:
        allowed = ", ".join(sorted(allowed_values))
        raise ValueError(f"{label} must be one of: {allowed}")


def get_scenario_metadata(config):
    """Return the normalized scenario metadata block."""
    scenario = config.get("scenario")
    if not isinstance(scenario, dict):
        raise ValueError("scenario must be a mapping")
    return scenario


def get_scenario_type(config):
    """Return the explicit scenario type."""
    scenario = get_scenario_metadata(config)
    scenario_type = scenario.get("type")
    validate_allowed_value(
        scenario_type,
        {
            SCENARIO_TYPE_PERSONAL_CODE,
            SCENARIO_TYPE_TOUR_DATA,
            SCENARIO_TYPE_EVENT_DATA,
            SCENARIO_TYPE_TOUR_REGISTRATION,
        },
        "scenario.type",
    )
    return scenario_type


def get_scenario_mode(config):
    """Return the explicit scenario mode."""
    scenario = get_scenario_metadata(config)
    mode = scenario.get("mode")
    validate_allowed_value(
        mode,
        {SCENARIO_MODE_CREATE, SCENARIO_MODE_UPDATE},
        "scenario.mode",
    )
    return mode


def build_table_name(stack_name, table_name, tour_id=None):
    """Build a shared or tour-specific DynamoDB table name."""
    if tour_id:
        return f"{stack_name}-{table_name}-{tour_id}"
    return f"{stack_name}-{table_name}"


def get_table(dynamodb, stack_name, table_name, tour_id=None):
    """Return a DynamoDB Table resource using project naming rules."""
    return dynamodb.Table(build_table_name(stack_name, table_name, tour_id=tour_id))


def scan_table_items(
    table, filter_expression=None, projection_expression=None, limit=None
):
    """Scan all matching items from a DynamoDB table with optional filtering."""
    scan_kwargs = {}
    if filter_expression is not None:
        scan_kwargs["FilterExpression"] = filter_expression
    if projection_expression:
        scan_kwargs["ProjectionExpression"] = projection_expression

    items = []
    response = table.scan(**scan_kwargs)
    items.extend(response.get("Items", []))

    while "LastEvaluatedKey" in response:
        response = table.scan(
            **scan_kwargs,
            ExclusiveStartKey=response["LastEvaluatedKey"],
        )
        items.extend(response.get("Items", []))

    if limit is not None:
        return items[:limit]
    return items


def fetch_table_items(
    dynamodb,
    stack_name,
    table_name,
    *,
    tour_id=None,
    filter_expression=None,
    projection_expression=None,
    limit=None,
):
    """Fetch items from a shared or tour-specific table."""

    logger.info("Filtering %s items with filter: %s", table_name, filter_expression)
    table = get_table(dynamodb, stack_name, table_name, tour_id=tour_id)
    return scan_table_items(
        table,
        filter_expression=filter_expression,
        projection_expression=projection_expression,
        limit=limit,
    )


def fetch_table_item(dynamodb, stack_name, table_name, key, tour_id=None):
    """Fetch a single item from a shared or tour-specific table."""
    table = get_table(dynamodb, stack_name, table_name, tour_id=tour_id)
    response = table.get_item(Key=key)
    return response.get("Item")


def resolve_selection_filter(filter_config):
    """Convert a selection filter config into a DynamoDB condition."""
    if not filter_config:
        return None

    filter_type = filter_config.get("type")
    validate_allowed_value(
        filter_type,
        {"attribute_not_exists", "attribute_exists"},
        "selection.filter.type",
    )

    if filter_type == "attribute_not_exists":
        attribute_name = filter_config.get("attribute")
        if not attribute_name:
            raise ValueError(
                "selection.filter.attribute is required for attribute_not_exists"
            )
        return Attr(attribute_name).not_exists()

    if filter_type == "attribute_exists":
        attribute_name = filter_config.get("attribute")
        if not attribute_name:
            raise ValueError(
                "selection.filter.attribute is required for attribute_exists"
            )
        return Attr(attribute_name).exists()

    raise ValueError(f"Unsupported selection filter type: {filter_type}")


def resolve_selection_limit(limit_config, config):
    """Resolve a selection limit from a scenario config."""
    if limit_config is None:
        return None

    if isinstance(limit_config, int):
        if limit_config < 1:
            raise ValueError("selection.limit must be at least 1")
        return limit_config

    if not isinstance(limit_config, dict):
        raise ValueError("selection.limit must be an integer or mapping")

    limit_type = limit_config.get("type")
    validate_allowed_value(limit_type, {"reference_count"}, "selection.limit.type")

    source = limit_config.get("source")
    payload = config.get("payload", {})
    source_values = payload.get(source)
    if not isinstance(source_values, list):
        raise ValueError("selection.limit.source must reference a list under payload")
    return len(source_values)


def create_dynamodb_session(region=None):
    """Create a boto3 Session and DynamoDB resource."""
    session_kwargs = {}
    if region:
        session_kwargs["region_name"] = region
    session = boto3.Session(**session_kwargs)
    return session, session.resource("dynamodb")


def print_run_header(scenario_name, stack_name, seed, dry_run, extra_lines=None):
    """Log a consistent execution header for any scenario."""
    logger.info("%s", "=" * 60)
    logger.info("  Scenario : %s", scenario_name)
    logger.info("  Stack    : %s", stack_name)
    logger.info("  Seed     : %s", seed)
    logger.info("  Mode     : %s", "DRY RUN" if dry_run else "DynamoDB")
    for line in extra_lines or []:
        logger.info("  %s", line)
    logger.info("%s", "=" * 60)


# ============================================================================
# DynamoDB READ — EXISTING DATA
# ============================================================================


def fetch_rider_profiles(dynamodb, stack_name):
    """
    Fetch all rider profiles from the shared RiderProfile table.

    Returns list of profile dicts.
    """
    return fetch_table_items(dynamodb, stack_name, "RiderProfile")


def fetch_tour(dynamodb, stack_name, tour_id):
    """
    Fetch tour record from TourMaster table.

    Returns tour dict or None if not found.
    """
    return fetch_table_item(
        dynamodb,
        stack_name,
        "TourMaster",
        {"tourId": tour_id},
    )


def fetch_tour_riders(dynamodb, stack_name, tour_id, status_in=None, limit=None):
    """
    Fetch existing rider IDs from the tour-specific TourRider table.

    Used by event-engine scenarios, which populate activity records against
    riders already registered by a prior tour-data scenario run rather than
    creating new riders themselves.
    """
    filter_expression = Attr("status").is_in(list(status_in)) if status_in else None
    items = fetch_table_items(
        dynamodb,
        stack_name,
        "TourRider",
        tour_id=tour_id,
        filter_expression=filter_expression,
    )
    rider_ids = sorted(
        (item["riderId"] for item in items),
        key=lambda rider_id: int(re.sub(r"\D", "", rider_id) or 0),
    )
    if limit is not None:
        rider_ids = rider_ids[:limit]
    return rider_ids


def validate_scenario_contract(config):
    """Validate the common scenario header shared by all scenario types."""
    scenario = get_scenario_metadata(config)
    if not scenario.get("name"):
        raise ValueError("scenario.name is required")
    if not scenario.get("description"):
        raise ValueError("scenario.description is required")

    scenario_type = get_scenario_type(config)
    mode = get_scenario_mode(config)
    expected_mode = {
        SCENARIO_TYPE_PERSONAL_CODE: SCENARIO_MODE_UPDATE,
        SCENARIO_TYPE_TOUR_DATA: SCENARIO_MODE_CREATE,
        SCENARIO_TYPE_EVENT_DATA: SCENARIO_MODE_CREATE,
        SCENARIO_TYPE_TOUR_REGISTRATION: SCENARIO_MODE_CREATE,
    }[scenario_type]
    if mode != expected_mode:
        raise ValueError(
            f"scenario.mode must be '{expected_mode}' for scenario.type '{scenario_type}'"
        )


def load_to_dynamodb(dynamodb, table_name, items):
    """Load items into a DynamoDB table using batch_writer."""
    table = dynamodb.Table(table_name)

    loaded = 0
    failed = 0
    with table.batch_writer() as batch:
        for item in items:
            try:
                batch.put_item(Item=item)
                loaded += 1
            except ClientError as e:
                failed += 1
                logger.warning("    Failed: %s", e.response["Error"]["Message"])

    return loaded, failed


# ============================================================================
# DRY RUN - JSON OUTPUT
# ============================================================================


def write_json(data, filepath):
    """Write data to a JSON file, converting Decimals to numbers."""

    def _default(obj):
        if isinstance(obj, Decimal):
            return float(obj) if obj != int(obj) else int(obj)
        raise TypeError(f"Not JSON serializable: {type(obj)}")

    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=_default)
    logger.info("  Written: %s (%s items)", filepath, len(data))


def query_all_items(
    table, key_condition, projection_expression=None, expression_attribute_names=None
):
    """Query every page of items matching a key condition."""
    kwargs = {"KeyConditionExpression": key_condition}
    if projection_expression:
        kwargs["ProjectionExpression"] = projection_expression
    if expression_attribute_names:
        kwargs["ExpressionAttributeNames"] = expression_attribute_names
    items = []
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            return items
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def delete_items(table, keys):
    """Batch-delete items by key and return the count."""
    with table.batch_writer() as batch:
        for key in keys:
            batch.delete_item(Key=key)
    return len(keys)


def format_sequence_id(kind_cfg, number):
    """Format an ID like the API does (prefix + optionally zero-padded number)."""
    pad = int(kind_cfg.get("padLength") or 0)
    digits = f"{number:0{pad}d}" if pad else str(number)
    return f"{kind_cfg['prefix']}{digits}"


def parse_sequence_number(kind_cfg, value):
    """Return the number of an ID in the kind's format, or None."""
    prefix = kind_cfg["prefix"]
    if not isinstance(value, str) or not value.startswith(prefix):
        return None
    digits = value[len(prefix) :]
    if not digits.isdigit() or format_sequence_id(kind_cfg, int(digits)) != value:
        return None
    return int(digits)
