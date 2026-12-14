"""Column mappings of bank statement CSV files (``BANK_CSV_FORMAT/<formatId>``)."""

import re
from typing import Any, Dict, List, Optional

from dynamodb_utils import get_table, query_items
from validation import ValidationError

from foundation import audit
from foundation.defaults import BANK_CSV_FORMAT_DEFAULT
from foundation.errors import PaymentError

CONFIG_TYPE = "BANK_CSV_FORMAT"
DEFAULT_ID = "DEFAULT"
FIELDS = (
    "headers",
    "headerRowIndex",
    "delimiter",
    "dateFormats",
    "decimalSeparator",
    "referencePatterns",
    "maxFileBytes",
)
COLUMNS = ("date", "type", "description", "debit", "credit")
MAX_FILE_BYTES = 5242880
MAX_PATTERN_LENGTH = 200

_FORMAT_ID = re.compile(r"[A-Z0-9_-]{1,40}")
_PROVIDER = re.compile(r"[a-z][a-z0-9-]{0,29}")

Format = Dict[str, Any]


def _date_tokens(value: str) -> Optional[List[str]]:
    """The day, month and year parts of a format such as ``DD/MM/YYYY`` or
    ``DD MMM YY``; ``None`` when it is not one.
    """
    parts = re.split(r"[-/. ]", value)
    kinds = {part[:1] for part in parts}
    valid = {"DD", "MM", "MMM", "YYYY", "YY"}
    if len(parts) != 3 or kinds != {"D", "M", "Y"} or not set(parts) <= valid:
        return None
    return parts


def validate_format_id(format_id: str) -> str:
    """The ``formatId``, if it has the shape of one."""
    if not isinstance(format_id, str) or not _FORMAT_ID.fullmatch(format_id):
        raise ValidationError("formatId must be 1-40 of A-Z, 0-9, _ and -")
    return format_id


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _text(value: Any, maximum: int) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= maximum


def _validate_headers(headers: Any) -> None:
    _require(
        isinstance(headers, dict)
        and set(headers) == set(COLUMNS)
        and all(_text(name, 100) for name in headers.values()),
        f"headers must name the columns: {', '.join(COLUMNS)}",
    )
    names = {name.strip().lower() for name in headers.values()}
    _require(len(names) == len(COLUMNS), "headers must be different columns")


def _validate_pattern(pattern: Any, field: str) -> None:
    _require(
        _text(pattern, MAX_PATTERN_LENGTH),
        f"{field} must be 1-{MAX_PATTERN_LENGTH} characters",
    )
    try:
        re.compile(pattern)
    except re.error as error:
        raise ValidationError(f"{field} is not a valid regular expression") from error


def _validate_patterns(patterns: Any) -> None:
    _require(
        isinstance(patterns, dict)
        and set(patterns) == {"utr", "settlementId"}
        and isinstance(patterns["settlementId"], dict)
        and len(patterns["settlementId"]) <= 10,
        "referencePatterns must be { utr, settlementId: { <provider>: pattern } }",
    )
    _validate_pattern(patterns["utr"], "referencePatterns.utr")
    for provider, pattern in patterns["settlementId"].items():
        _require(
            bool(_PROVIDER.fullmatch(provider)),
            "referencePatterns.settlementId keys must be provider names",
        )
        _validate_pattern(pattern, f"referencePatterns.settlementId.{provider}")


def validate_format(body: Dict[str, Any]) -> Format:
    """All fields of a format; it is replaced as a whole."""
    _require(set(body) == set(FIELDS), f"The body must have: {', '.join(FIELDS)}")
    _validate_headers(body["headers"])
    index = body["headerRowIndex"]
    _require(
        type(index) is int  # pylint: disable=unidiomatic-typecheck
        and 0 <= index <= 100,
        "headerRowIndex must be an integer from 0 to 100",
    )
    delimiter = body["delimiter"]
    _require(
        isinstance(delimiter, str) and len(delimiter) == 1 and delimiter not in '"\r\n',
        "delimiter must be one character",
    )
    date_formats = body["dateFormats"]
    _require(
        isinstance(date_formats, list)
        and 1 <= len(date_formats) <= 5
        and all(isinstance(v, str) and _date_tokens(v) for v in date_formats),
        "dateFormats must be 1-5 formats of DD, MM or MMM, and YYYY or YY",
    )
    _require(body["decimalSeparator"] in (".", ","), "decimalSeparator must be . or ,")
    _validate_patterns(body["referencePatterns"])
    size = body["maxFileBytes"]
    _require(
        type(size) is int  # pylint: disable=unidiomatic-typecheck
        and 1 <= size <= MAX_FILE_BYTES,
        f"maxFileBytes must be from 1 to {MAX_FILE_BYTES}",
    )
    return dict(body)


def _view(format_id: str, config: Format) -> Format:
    return {
        "formatId": format_id,
        **{field: config.get(field) for field in FIELDS},
        "headerRowIndex": int(config.get("headerRowIndex") or 0),
        "maxFileBytes": int(config.get("maxFileBytes") or MAX_FILE_BYTES),
        "edited": bool(config.get("edited")),
    }


def _key(format_id: str) -> Dict[str, str]:
    return {"configType": CONFIG_TYPE, "configId": format_id}


def _current_item(format_id: str) -> Optional[Dict[str, Any]]:
    table = get_table("APP_CONFIG_TABLE")
    return table.get_item(Key=_key(format_id), ConsistentRead=True).get("Item")


def require_format(format_id: str) -> Format:
    """The format, or ``404``. ``DEFAULT`` exists even when it was never seeded."""
    item = _current_item(format_id)
    if item:
        return _view(format_id, item["config"])
    if format_id == DEFAULT_ID:
        return _view(format_id, BANK_CSV_FORMAT_DEFAULT)
    raise PaymentError("BANK_FORMAT_NOT_FOUND", "Bank format not found", 404)


def list_formats() -> List[Format]:
    """Every format, by ID."""
    items = query_items(
        "APP_CONFIG_TABLE",
        key_condition_expression="configType = :type",
        expression_values={":type": CONFIG_TYPE},
    )
    configs = {DEFAULT_ID: BANK_CSV_FORMAT_DEFAULT}
    configs.update({item["configId"]: item["config"] for item in items})
    return [_view(format_id, configs[format_id]) for format_id in sorted(configs)]


def save_format(format_id: str, body: Dict[str, Any], actor: str) -> Format:
    """Create or replace a format. ``edited`` keeps the seed away from it."""
    config = {**validate_format(body), "edited": True}
    audit.save_config(
        format_id,
        _current_item(format_id),
        config,
        actor,
        config_type=CONFIG_TYPE,
        description=f"Bank statement CSV format {format_id}",
    )
    return _view(format_id, config)
