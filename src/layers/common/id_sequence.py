"""
Configurable tour ID sequences (pre-registration IDs and Rider IDs).

Format configuration lives in the shared ``AppConfig`` table:

    configType = ID_SEQUENCE
    configId   = DEFAULT            -> used by every tour
    configId   = TOUR#<tourId>      -> optional per-tour override (either kind)

Each item's ``config`` holds ``PRE_REGISTRATION`` and/or ``RIDER`` entries with
``prefix`` (1-4 letters A-Z), ``startAt`` (>= 1), ``maxValue`` and ``padLength``
(0 = no zero padding, e.g. ``R7``; 3 = ``R007``).

When a tour issues its first ID the resolved format is copied onto
``TourMaster.idSequenceConfig`` (the lock) and used from then on, so later
changes to ``DEFAULT`` never change the format of a tour that already issued IDs.
Counters are ``TourMaster.preRegistrationSeq`` and ``TourMaster.riderSeq``,
advanced with an atomic ``ADD``.
"""

from __future__ import annotations

import copy
from decimal import Decimal
import re
from typing import Any, Callable, Dict, Optional

from botocore.exceptions import ClientError

from dynamodb_utils import get_item, get_table, scan_tour_items
from logger import get_logger
from models import IdSequenceKind, utc_now_iso
from validation import ValidationError

logger = get_logger(__name__)

ID_SEQUENCE_CONFIG_TYPE = "ID_SEQUENCE"
DEFAULT_CONFIG_ID = "DEFAULT"
TOUR_CONFIG_PREFIX = "TOUR#"
MAX_SEQUENCE_VALUE = 999999
MAX_PAD_LENGTH = 6
PREFIX_PATTERN = re.compile(r"^[A-Z]{1,4}$")

COUNTER_ATTRIBUTES = {
    IdSequenceKind.PRE_REGISTRATION.value: "preRegistrationSeq",
    IdSequenceKind.RIDER.value: "riderSeq",
}

BUILT_IN_DEFAULT: Dict[str, Dict[str, Any]] = {
    IdSequenceKind.PRE_REGISTRATION.value: {
        "prefix": "P",
        "startAt": 1,
        "maxValue": 999,
        "padLength": 0,
    },
    IdSequenceKind.RIDER.value: {
        "prefix": "R",
        "startAt": 1,
        "maxValue": 999,
        "padLength": 0,
    },
}


class IdSequenceError(Exception):
    """A business error raised while issuing or validating an ID."""

    def __init__(self, code: str, message: str, status_code: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Configuration validation and resolution
# ---------------------------------------------------------------------------


def _int_field(entry: Dict[str, Any], name: str, kind: str) -> int:
    value = entry.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{kind}.{name} must be an integer",
            {"field": f"config.{kind}.{name}", "value": value},
        )
    return value


def validate_kind_config(kind: str, entry: Any) -> Dict[str, Any]:
    """Validate and normalise one ID kind entry."""
    if not isinstance(entry, dict):
        raise ValidationError(f"{kind} must be an object", {"field": f"config.{kind}"})
    prefix = entry.get("prefix")
    if not isinstance(prefix, str) or not PREFIX_PATTERN.match(prefix):
        raise ValidationError(
            f"{kind}.prefix must be 1-4 uppercase letters A-Z",
            {"field": f"config.{kind}.prefix", "value": prefix},
        )
    start_at = _int_field(entry, "startAt", kind)
    max_value = _int_field(entry, "maxValue", kind)
    pad_length = _int_field(entry, "padLength", kind)
    if start_at < 1:
        raise ValidationError(
            f"{kind}.startAt must be at least 1",
            {"field": f"config.{kind}.startAt", "value": start_at},
        )
    if max_value < start_at or max_value > MAX_SEQUENCE_VALUE:
        raise ValidationError(
            f"{kind}.maxValue must be between startAt and {MAX_SEQUENCE_VALUE}",
            {"field": f"config.{kind}.maxValue", "value": max_value},
        )
    if pad_length < 0 or pad_length > MAX_PAD_LENGTH:
        raise ValidationError(
            f"{kind}.padLength must be between 0 and {MAX_PAD_LENGTH}",
            {"field": f"config.{kind}.padLength", "value": pad_length},
        )
    unknown = sorted(set(entry) - {"prefix", "startAt", "maxValue", "padLength"})
    if unknown:
        raise ValidationError(
            f"Unsupported {kind} field(s): {', '.join(unknown)}",
            {"field": f"config.{kind}.{unknown[0]}"},
        )
    return {
        "prefix": prefix,
        "startAt": start_at,
        "maxValue": max_value,
        "padLength": pad_length,
    }


def validate_sequence_config(config: Any, require_all: bool) -> Dict[str, Any]:
    """Validate an ID_SEQUENCE ``config`` object.

    ``require_all`` is used for ``DEFAULT`` (both kinds required). Tour
    overrides may define either kind; a missing kind falls back to DEFAULT.
    """
    if not isinstance(config, dict) or not config:
        raise ValidationError("config must be a non-empty object", {"field": "config"})
    kinds = {kind.value for kind in IdSequenceKind}
    unknown = sorted(set(config) - kinds)
    if unknown:
        raise ValidationError(
            f"Unsupported ID kind(s): {', '.join(unknown)}",
            {"field": f"config.{unknown[0]}", "allowed": sorted(kinds)},
        )
    if require_all:
        missing = sorted(kinds - set(config))
        if missing:
            raise ValidationError(
                f"DEFAULT must define every ID kind; missing {', '.join(missing)}",
                {"field": f"config.{missing[0]}"},
            )
    return {kind: validate_kind_config(kind, entry) for kind, entry in config.items()}


def _check_distinct_prefixes(resolved: Dict[str, Dict[str, Any]]) -> None:
    prefixes = [resolved[kind]["prefix"] for kind in resolved]
    if len(prefixes) != len(set(prefixes)):
        raise ValidationError(
            "Pre-registration ID and Rider ID prefixes must differ",
            {"field": "config", "value": prefixes},
        )


def _config_item(config_id: str) -> Optional[Dict[str, Any]]:
    return get_item(
        "APP_CONFIG_TABLE",
        {"configType": ID_SEQUENCE_CONFIG_TYPE, "configId": config_id},
    )


def _default_config() -> Dict[str, Dict[str, Any]]:
    item = _config_item(DEFAULT_CONFIG_ID)
    stored = (item or {}).get("config")
    if isinstance(stored, dict):
        try:
            return validate_sequence_config(_plain(stored), require_all=True)
        except ValidationError:
            logger.warning("Stored ID_SEQUENCE DEFAULT is invalid; using built-in")
    return copy.deepcopy(BUILT_IN_DEFAULT)


def _plain(value: Any) -> Any:
    """Convert DynamoDB Decimals to ints for config values."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def merge_with_default(
    override: Optional[Dict[str, Any]],
    default: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Merge a tour override over the default and validate the result."""
    resolved = copy.deepcopy(default if default is not None else _default_config())
    for kind, entry in (override or {}).items():
        resolved[kind] = dict(entry)
    _check_distinct_prefixes(resolved)
    return resolved


def get_tour(tour_id: str) -> Optional[Dict[str, Any]]:
    return get_item("TOUR_MASTER_TABLE", {"tourId": tour_id})


def is_tour_locked(tour: Optional[Dict[str, Any]]) -> bool:
    return bool((tour or {}).get("idSequenceConfig"))


def resolve_id_sequence_config(
    tour_id: str, tour: Optional[Dict[str, Any]] = None
) -> Dict[str, Dict[str, Any]]:
    """Return the tour's effective format: the lock when set, else TOUR# over DEFAULT."""
    tour = tour if tour is not None else get_tour(tour_id)
    if is_tour_locked(tour):
        return _plain(tour["idSequenceConfig"])
    override_item = _config_item(f"{TOUR_CONFIG_PREFIX}{tour_id}")
    override = None
    if override_item and isinstance(override_item.get("config"), dict):
        override = validate_sequence_config(
            _plain(override_item["config"]), require_all=False
        )
    return merge_with_default(override)


# ---------------------------------------------------------------------------
# Formatting and parsing
# ---------------------------------------------------------------------------


def format_id(kind_config: Dict[str, Any], number: int) -> str:
    pad = int(kind_config.get("padLength") or 0)
    digits = f"{number:0{pad}d}" if pad else str(number)
    return f"{kind_config['prefix']}{digits}"


def parse_id(kind_config: Dict[str, Any], value: Any) -> Optional[int]:
    """Return the number when ``value`` exactly matches the kind's format and range."""
    if not isinstance(value, str):
        return None
    prefix = kind_config["prefix"]
    if not value.startswith(prefix):
        return None
    digits = value[len(prefix) :]
    if not digits.isdigit():
        return None
    number = int(digits)
    if format_id(kind_config, number) != value:
        return None
    if number < int(kind_config["startAt"]) or number > int(kind_config["maxValue"]):
        return None
    return number


def validate_manual_id(kind_config: Dict[str, Any], value: Any) -> int:
    """Validate a manually supplied ID against the kind's format."""
    number = parse_id(kind_config, value)
    if number is None:
        example = format_id(kind_config, int(kind_config["startAt"]))
        raise IdSequenceError(
            "INVALID_ID_FORMAT",
            f"{value} does not match this tour's ID format (for example {example}, "
            f"up to {format_id(kind_config, int(kind_config['maxValue']))})",
            status_code=400,
        )
    return number


# ---------------------------------------------------------------------------
# Locking and issuing
# ---------------------------------------------------------------------------


def _highest_existing_rider_number(tour_id: str, rider_config: Dict[str, Any]) -> int:
    highest = 0
    for item in scan_tour_items("TourRider", tour_id):
        number = parse_id(rider_config, item.get("riderId"))
        if number is not None and number > highest:
            highest = number
    return highest


def lock_tour_id_config(tour_id: str) -> Dict[str, Dict[str, Any]]:
    """Copy the resolved format onto TourMaster the first time an ID is issued.

    The first lock also starts ``riderSeq`` after the highest Rider ID already in
    ``TourRider`` (e.g. riders seeded by scripts), so automatic allocation
    continues after them.
    """
    tour = get_tour(tour_id)
    if not tour:
        raise IdSequenceError("TOUR_NOT_FOUND", f"Tour {tour_id} not found", 404)
    if is_tour_locked(tour):
        return _plain(tour["idSequenceConfig"])

    resolved = resolve_id_sequence_config(tour_id, tour)
    rider_config = resolved[IdSequenceKind.RIDER.value]
    highest = _highest_existing_rider_number(tour_id, rider_config)
    rider_seq = max(0, highest - int(rider_config["startAt"]) + 1)
    try:
        get_table("TOUR_MASTER_TABLE").update_item(
            Key={"tourId": tour_id},
            UpdateExpression=(
                "SET idSequenceConfig = :config, idSequenceLockedAt = :now, "
                "riderSeq = if_not_exists(riderSeq, :riderSeq), "
                "preRegistrationSeq = if_not_exists(preRegistrationSeq, :zero)"
            ),
            ConditionExpression=(
                "attribute_exists(tourId) AND attribute_not_exists(idSequenceConfig)"
            ),
            ExpressionAttributeValues={
                ":config": resolved,
                ":now": utc_now_iso(),
                ":riderSeq": rider_seq,
                ":zero": 0,
            },
        )
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            != "ConditionalCheckFailedException"
        ):
            raise
        tour = get_tour(tour_id)
        if is_tour_locked(tour):
            return _plain(tour["idSequenceConfig"])
        raise
    return resolved


def next_id(tour_id: str, kind: str) -> str:
    """Issue the next ID of ``kind`` for the tour (locks the format on first use)."""
    config = lock_tour_id_config(tour_id)
    kind_config = config[kind]
    counter = COUNTER_ATTRIBUTES[kind]
    table = get_table("TOUR_MASTER_TABLE")
    response = table.update_item(
        Key={"tourId": tour_id},
        UpdateExpression="ADD #counter :one",
        ExpressionAttributeNames={"#counter": counter},
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    issued = int(response["Attributes"][counter])
    number = int(kind_config["startAt"]) - 1 + issued
    if number > int(kind_config["maxValue"]):
        table.update_item(
            Key={"tourId": tour_id},
            UpdateExpression="ADD #counter :minusOne",
            ExpressionAttributeNames={"#counter": counter},
            ExpressionAttributeValues={":minusOne": -1},
        )
        raise IdSequenceError(
            "ID_SEQUENCE_EXHAUSTED",
            f"No more {kind} IDs are available for this tour "
            f"(maximum {format_id(kind_config, int(kind_config['maxValue']))})",
        )
    return format_id(kind_config, number)


def next_free_id(
    tour_id: str,
    kind: str,
    is_taken: Callable[[str], bool],
    max_attempts: int = 50,
) -> str:
    """Issue the next ID that ``is_taken`` reports as free (skips manual IDs)."""
    for _ in range(max_attempts):
        candidate = next_id(tour_id, kind)
        if not is_taken(candidate):
            return candidate
    raise IdSequenceError(
        "ID_SEQUENCE_CONFLICT",
        f"Could not find a free {kind} ID after {max_attempts} attempts",
    )


# ---------------------------------------------------------------------------
# Admin config (PUT /v1/admin/config/ID_SEQUENCE/{configId})
# ---------------------------------------------------------------------------


def validate_admin_item(config_id: str, config: Any) -> Dict[str, Any]:
    """Validate an ID_SEQUENCE admin write and return the normalised config.

    Raises ValidationError for bad input and IdSequenceError for a locked tour or
    an unknown tour.
    """
    if config_id == DEFAULT_CONFIG_ID:
        normalised = validate_sequence_config(config, require_all=True)
        _check_distinct_prefixes(normalised)
        return normalised
    if not config_id.startswith(TOUR_CONFIG_PREFIX):
        raise ValidationError(
            "ID_SEQUENCE configId must be DEFAULT or TOUR#<tourId>",
            {"field": "configId", "value": config_id},
        )
    tour_id = config_id[len(TOUR_CONFIG_PREFIX) :]
    tour = get_tour(tour_id)
    if not tour:
        raise IdSequenceError("TOUR_NOT_FOUND", f"Tour {tour_id} not found", 404)
    if is_tour_locked(tour):
        raise IdSequenceError(
            "ID_SEQUENCE_LOCKED",
            f"Tour {tour_id} has already issued IDs; its ID format can no longer change",
        )
    normalised = validate_sequence_config(config, require_all=False)
    merge_with_default(normalised)
    return normalised


def tour_sequence_summary(tour: Dict[str, Any]) -> Dict[str, Any]:
    """Read-only ID sequence fields added to tour responses."""
    return {
        "idSequenceLocked": is_tour_locked(tour),
        "preRegistrationSeq": int(tour.get("preRegistrationSeq") or 0),
        "riderSeq": int(tour.get("riderSeq") or 0),
    }
