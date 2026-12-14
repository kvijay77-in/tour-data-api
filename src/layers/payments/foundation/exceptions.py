"""Cases that need an organizer (``EXCEPTION#`` items of ``PaymentReconciliation``).

An ID is derived from the type and the subject, so a case is raised only once. The list
also shows the unmatched bank statement lines, which are not copied into exceptions.
"""

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from botocore.exceptions import ClientError

from dynamodb_utils import get_table, query_items, shared_table_name
from models import utc_now_iso
from validation import ValidationError, validate_tour_id

from foundation import audit, notify, paging
from foundation.errors import PaymentError
from foundation.lookup import RETENTION
from foundation.store import Operation, state_changed

UNKNOWN_ATTEMPT = "UNKNOWN_ATTEMPT"
DUPLICATE_PAYMENT = "DUPLICATE_PAYMENT"
OVERPAYMENT = "OVERPAYMENT"
LATE_COMPLETION = "LATE_COMPLETION"
STATUS_NOT_APPLIED = "STATUS_NOT_APPLIED"
REFUND_FAILED = "REFUND_FAILED"
REVERSAL = "REVERSAL"
DISPUTE = "DISPUTE"
SETTLEMENT_MISSING = "SETTLEMENT_MISSING"
SETTLEMENT_MISMATCH = "SETTLEMENT_MISMATCH"
SETTLEMENT_UNKNOWN = "SETTLEMENT_UNKNOWN"
BANK_LINE_UNMATCHED = "BANK_LINE_UNMATCHED"
TYPES = (
    UNKNOWN_ATTEMPT,
    DUPLICATE_PAYMENT,
    OVERPAYMENT,
    LATE_COMPLETION,
    STATUS_NOT_APPLIED,
    REFUND_FAILED,
    REVERSAL,
    DISPUTE,
    SETTLEMENT_MISSING,
    SETTLEMENT_MISMATCH,
    SETTLEMENT_UNKNOWN,
    BANK_LINE_UNMATCHED,
)

OPEN = "OPEN"
RESOLVED = "RESOLVED"
# ``TypeStatusIndex`` keys of the bank statement lines that have no match yet.
UNMATCHED_BANK_LINES = "BANK_LINE#UNMATCHED"
OPEN_BANK_LINES = (UNMATCHED_BANK_LINES, "BANK_LINE#SUGGESTED")
MAX_NOTE_LENGTH = 500

_FIELDS = (
    "exceptionId",
    "type",
    "status",
    "tourId",
    "orderId",
    "details",
    "createdAt",
    "note",
    "resolvedAt",
    "resolvedBy",
)

Record = Dict[str, Any]


def _by_status(partition: str, tour_id: Optional[str] = None) -> List[Record]:
    values = {":partition": partition}
    if tour_id:
        values[":tourId"] = tour_id
    return query_items(
        "PAYMENT_RECONCILIATION_TABLE",
        key_condition_expression="gsi1pk = :partition",
        expression_values=values,
        index_name="TypeStatusIndex",
        filter_expression="tourId = :tourId" if tour_id else None,
    )


def open_count(tour_id: str) -> int:
    """The tour's exceptions that still need an organizer."""
    return len(_by_status(f"EXCEPTION#{OPEN}", tour_id))


def open_count_of(kind: str) -> int:
    """Open exceptions of one type, across all tours."""
    return sum(item["type"] == kind for item in _by_status(f"EXCEPTION#{OPEN}"))


def exception_id(
    kind: str, tour_id: Optional[str], order_id: Optional[str], subject: str
) -> str:
    """``exc_<hash>`` of the case."""
    text = f"{kind}#{tour_id or ''}#{order_id or ''}#{subject}"
    return f"exc_{hashlib.sha256(text.encode()).hexdigest()[:26]}"


def exception_op(
    kind: str,
    tour_id: Optional[str],
    order_id: Optional[str],
    subject: str,
    details: Optional[Dict[str, Any]] = None,
) -> Operation:
    """The write of a new open exception, for the caller's transaction.

    ``subject`` is what the case is about, such as an attempt ID. ``details``
    carries identifiers and normalised codes only. ``tour_id`` and ``order_id``
    are left out of cases that belong to no tour.
    """
    identifier = exception_id(kind, tour_id, order_id, subject)
    now = utc_now_iso()
    item = {
        "pk": f"EXCEPTION#{identifier}",
        "sk": "META",
        "gsi1pk": f"EXCEPTION#{OPEN}",
        "gsi1sk": now,
        "exceptionId": identifier,
        "type": kind,
        "status": OPEN,
        "tourId": tour_id,
        "orderId": order_id,
        "details": details or {},
        "createdAt": now,
        "expiresAt": _expires_at(),
    }
    return {
        "Put": {
            "TableName": shared_table_name("PAYMENT_RECONCILIATION_TABLE"),
            "Item": {name: value for name, value in item.items() if value is not None},
            "ConditionExpression": "attribute_not_exists(pk)",
        }
    }


def announce(operations: List[Operation]) -> None:
    """Tell the administrators about the cases a committed transaction opened.

    A failed refund has its own alert, so it is not announced a second time.
    """
    for operation in operations:
        item = operation.get("Put", {}).get("Item", {})
        if item.get("gsi1pk") == f"EXCEPTION#{OPEN}" and item["type"] != REFUND_FAILED:
            notify.exception_raised(item)


def raise_exception(
    kind: str,
    tour_id: Optional[str],
    order_id: Optional[str],
    subject: str,
    details: Optional[Dict[str, Any]] = None,
) -> str:
    """``exception_op`` on its own, with the alert of a new case.

    Raising a case again changes nothing and tells nobody.
    """
    put = exception_op(kind, tour_id, order_id, subject, details)["Put"]
    try:
        get_table("PAYMENT_RECONCILIATION_TABLE").put_item(
            Item=put["Item"], ConditionExpression=put["ConditionExpression"]
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    else:
        notify.exception_raised(put["Item"])
    return put["Item"]["exceptionId"]


def _expires_at() -> int:
    return int((datetime.now(timezone.utc) + RETENTION).timestamp())


def _view(item: Record) -> Record:
    return {field: item.get(field) for field in _FIELDS}


def _bank_line_view(line: Record) -> Record:
    """An unmatched bank line as a case; it is cleared by matching or ignoring it."""
    return {
        "type": BANK_LINE_UNMATCHED,
        "status": OPEN,
        "lineId": line["lineId"],
        "tourId": None,
        "orderId": None,
        "details": {"uploadId": line.get("uploadId")},
        "createdAt": line["createdAt"],
    }


def filters_of(query: Dict[str, str]) -> Dict[str, str]:
    """The validated filters of the query string; ``status`` defaults to ``OPEN``."""
    found = {name: query[name] for name in ("tourId", "type") if query.get(name)}
    found["status"] = query.get("status") or OPEN
    if found["status"] not in (OPEN, RESOLVED):
        raise ValidationError("status must be OPEN or RESOLVED")
    if "tourId" in found:
        validate_tour_id(found["tourId"])
    if "type" in found and found["type"] not in TYPES:
        raise ValidationError("type is not an exception type")
    return found


def list_exceptions(
    filters: Dict[str, str],
    limit: int,
    next_token: Optional[str],
    with_bank_lines: bool,
) -> Dict[str, Any]:
    """``{exceptions, nextToken}``, newest first.

    ``with_bank_lines`` is for callers who may reconcile. Bank lines belong to no
    tour and are only ever open.
    """
    after = paging.decode_token(next_token)
    kind = filters.get("type")
    found: List[Record] = []
    if kind != BANK_LINE_UNMATCHED:
        items = _by_status(f"EXCEPTION#{filters['status']}", filters.get("tourId"))
        found = [_view(item) for item in items if not kind or item["type"] == kind]
    if (
        with_bank_lines
        and kind in (None, BANK_LINE_UNMATCHED)
        and filters["status"] == OPEN
        and "tourId" not in filters
    ):
        for partition in OPEN_BANK_LINES:
            found += map(_bank_line_view, _by_status(partition))

    # Sorted and paged by one key, which bank lines carry under their own name.
    keyed = [
        {**item, "key": item.get("exceptionId") or item["lineId"]} for item in found
    ]
    page, token = paging.page(
        paging.newest_first(keyed, "key"), limit, after, id_field="key"
    )
    return {
        "exceptions": [
            {name: value for name, value in item.items() if name != "key"}
            for item in page
        ],
        "nextToken": token,
    }


def validate_resolution(body: Dict[str, Any]) -> str:
    """The required ``note``."""
    note = body.get("note")
    if set(body) != {"note"} or not isinstance(note, str):
        raise ValidationError("The body must be { note }")
    if not 1 <= len(note.strip()) <= MAX_NOTE_LENGTH:
        raise ValidationError(f"note must be 1-{MAX_NOTE_LENGTH} characters")
    return note.strip()


def resolve(identifier: str, note: str, actor: str) -> Record:
    """Close an open case with an audited note. It moves no money."""
    table = get_table("PAYMENT_RECONCILIATION_TABLE")
    key = {"pk": f"EXCEPTION#{identifier}", "sk": "META"}
    item = table.get_item(Key=key, ConsistentRead=True).get("Item")
    if not item:
        raise PaymentError("PAYMENT_EXCEPTION_NOT_FOUND", "Exception not found", 404)
    changes = {
        "status": RESOLVED,
        "gsi1pk": f"EXCEPTION#{RESOLVED}",
        "note": note,
        "resolvedAt": utc_now_iso(),
        "resolvedBy": actor,
    }
    try:
        table.update_item(
            Key=key,
            UpdateExpression="SET "
            + ", ".join(f"#{name} = :{name}" for name in changes),
            ConditionExpression="#status = :open",
            ExpressionAttributeNames={f"#{name}": name for name in changes},
            ExpressionAttributeValues={
                **{f":{name}": value for name, value in changes.items()},
                ":open": OPEN,
            },
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        raise state_changed() from error
    audit.log_audit("PAYMENT_EXCEPTION_RESOLVED", actor, exceptionId=identifier)
    return _view({**item, **changes})
