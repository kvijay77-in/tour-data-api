"""Bank statement lines: storage, listing, and the organizer's match, unmatch and ignore.

``UPLOAD#<uploadId>`` / ``LINE#<row>`` of ``PaymentReconciliation``. Every change is kept
in the line's ``history``.
"""

import hashlib
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from dynamodb_utils import get_table, query_items, shared_table_name
from models import utc_now_iso
from validation import ValidationError, validate_tour_id

from foundation import audit, bank_targets, paging, store, timeline
from foundation.api import validate_id
from foundation.bank_matching import MATCHED, MAX_TARGETS, SUGGESTED, UNMATCHED
from foundation.errors import PaymentError
from foundation.lookup import RETENTION

MANUAL = "MANUAL"
IGNORED = "IGNORED"
STATUSES = (MATCHED, SUGGESTED, UNMATCHED, IGNORED, MANUAL)
HAS_MATCH = (MATCHED, MANUAL)
MAX_REASON_LENGTH = 500

_TABLE = "PAYMENT_RECONCILIATION_TABLE"
_LINE_ID = re.compile(r"(upl_[A-Za-z0-9]{1,40})-(\d{4,6})")
_FIELDS = (
    "lineId",
    "uploadId",
    "row",
    "date",
    "type",
    "description",
    "debitPaise",
    "creditPaise",
    "extractedRef",
    "matchStatus",
    "matchedTo",
    "history",
    "suggestions",
)

Record = Dict[str, Any]


def _key(upload_id: str, row: int) -> Dict[str, str]:
    return {"pk": f"UPLOAD#{upload_id}", "sk": f"LINE#{row:06d}"}


def line_id_of(upload_id: str, row: int) -> str:
    """``<uploadId>-<row>``."""
    return f"{upload_id}-{row:04d}"


def hash_key(line_hash: str) -> Dict[str, str]:
    """``LINEHASH#``: a line of this content was imported."""
    return {"pk": f"LINEHASH#{line_hash}", "sk": "META"}


def line_hashes(rows: List[Record]) -> List[str]:
    """One hash for each row, of its date, amounts and description.

    Rows of one file that look the same are numbered, so two real payments of the same
    amount are both kept, while the same rows of a later statement are skipped.
    """
    seen: Dict[str, int] = {}
    found = []
    for row in rows:
        content = "|".join(
            (
                row["date"],
                str(row["debitPaise"]),
                str(row["creditPaise"]),
                " ".join(row["description"].split()),
            )
        )
        seen[content] = seen.get(content, 0) + 1
        found.append(hashlib.sha256(f"{content}|{seen[content]}".encode()).hexdigest())
    return found


def _expires_at() -> int:
    return int((datetime.now(timezone.utc) + RETENTION).timestamp())


def _history(
    action: str, actor: str, current: Optional[str], status: str, **details: Any
) -> Record:
    entry = {
        "at": utc_now_iso(),
        "actor": actor,
        "action": action,
        "from": current,
        "to": status,
        **details,
    }
    return {name: value for name, value in entry.items() if value is not None}


def _indexed(item: Record) -> Record:
    """The item with the index keys of its status, without absent values."""
    item["gsi1pk"] = f"BANK_LINE#{item['matchStatus']}"
    item["gsi1sk"] = f"{item['date']}#{item['lineId']}"
    return {name: value for name, value in item.items() if value is not None}


def import_ops(upload_id: str, line: Record, line_hash: str) -> List[store.Operation]:
    """Store a matched line and its hash, and claim its targets.

    ``line`` is a parsed row after ``bank_matching.match``. The write fails as a whole
    when the line was imported before or a target was taken meanwhile.
    """
    identifier = line_id_of(upload_id, line["row"])
    status = line["matchStatus"]
    matched_to = [bank_targets.reference_of(t) for t in line["targets"]]
    history = []
    if status != UNMATCHED:
        action = "AUTO_MATCHED" if status == MATCHED else "SUGGESTED"
        details = {"targets": matched_to} if matched_to else {}
        history.append(_history(action, timeline.SYSTEM, None, status, **details))
    item = {
        **_key(upload_id, line["row"]),
        **{
            name: line[name]
            for name in (
                "row",
                "date",
                "type",
                "description",
                "debitPaise",
                "creditPaise",
                "extractedRef",
                "matchStatus",
            )
        },
        "lineId": identifier,
        "uploadId": upload_id,
        "matchedTo": matched_to,
        "suggestions": [bank_targets.reference_of(s) for s in line["suggestions"]],
        "history": history,
        "expectedPaise": (
            sum(t["amountPaise"] for t in line["targets"]) if matched_to else None
        ),
        "version": 1,
        "createdAt": utc_now_iso(),
        "expiresAt": _expires_at(),
    }
    table = shared_table_name(_TABLE)
    new = "attribute_not_exists(pk)"
    return [
        {
            "Put": {
                "TableName": table,
                "Item": _indexed(item),
                "ConditionExpression": new,
            }
        },
        {
            "Put": {
                "TableName": table,
                "Item": {
                    **hash_key(line_hash),
                    "lineId": identifier,
                    "uploadId": upload_id,
                    "expiresAt": _expires_at(),
                },
                "ConditionExpression": new,
            }
        },
        *[bank_targets.claim_op(t, identifier) for t in line["targets"]],
    ]


# ----------------------------------------------------------------------------
# Reads
# ----------------------------------------------------------------------------


def view(item: Record) -> Record:
    """A line as the API returns it."""
    return {name: item.get(name) for name in _FIELDS}


def date_range(query: Dict[str, str]) -> Dict[str, str]:
    """The validated ``from`` and ``to`` dates of the query string."""
    found = {name: query[name] for name in ("from", "to") if query.get(name)}
    for name, value in found.items():
        try:
            valid = date.fromisoformat(value).isoformat() == value
        except ValueError:
            valid = False
        if not valid:
            raise ValidationError(f"{name} must be a date (YYYY-MM-DD)")
    if found.get("from", "") > found.get("to", "9999"):
        raise ValidationError("from must not be after to")
    return found


def filters_of(query: Dict[str, str]) -> Dict[str, str]:
    """The validated ``status``, ``uploadId``, ``from`` and ``to``."""
    found = date_range(query)
    if query.get("status"):
        if query["status"] not in STATUSES:
            raise ValidationError(f"status must be one of: {', '.join(STATUSES)}")
        found["status"] = query["status"]
    if query.get("uploadId"):
        found["uploadId"] = validate_id(query["uploadId"], "uploadId")
    return found


def find_lines(filters: Dict[str, str]) -> List[Record]:
    """The stored lines that fit the filters."""
    first, last = filters.get("from", "0000-00-00"), filters.get("to", "9999-99-99")
    if "uploadId" in filters:
        items = query_items(
            _TABLE,
            key_condition_expression="pk = :pk AND begins_with(sk, :line)",
            expression_values={
                ":pk": f"UPLOAD#{filters['uploadId']}",
                ":line": "LINE#",
            },
        )
        return [
            item
            for item in items
            if first <= item["date"] <= last
            and filters.get("status") in (None, item["matchStatus"])
        ]

    found: List[Record] = []
    for status in [filters["status"]] if "status" in filters else STATUSES:
        found += query_items(
            _TABLE,
            key_condition_expression="gsi1pk = :partition "
            "AND gsi1sk BETWEEN :first AND :last",
            expression_values={
                ":partition": f"BANK_LINE#{status}",
                ":first": first,
                # Sorts after every line of the last day.
                ":last": f"{last}~",
            },
            index_name="TypeStatusIndex",
        )
    return found


def list_lines(
    filters: Dict[str, str], limit: int, next_token: Optional[str]
) -> Dict[str, Any]:
    """``{lines, nextToken}``, the latest transaction date first."""
    after = paging.decode_token(next_token)
    # Paged by transaction date rather than by when it was imported.
    keyed = [{**item, "createdAt": item["date"]} for item in find_lines(filters)]
    page, token = paging.page(
        paging.newest_first(keyed, "lineId"), limit, after, id_field="lineId"
    )
    return {"lines": [view(item) for item in page], "nextToken": token}


# ----------------------------------------------------------------------------
# Organizer actions
# ----------------------------------------------------------------------------


def parse_line_id(line_id: str) -> Tuple[str, int]:
    """``(uploadId, row)``; ``404`` for anything that is not a line ID."""
    match = _LINE_ID.fullmatch(line_id or "")
    if not match:
        raise _not_found()
    return match.group(1), int(match.group(2))


def _not_found() -> PaymentError:
    return PaymentError("BANK_LINE_NOT_FOUND", "Bank line not found", 404)


def _already_matched() -> PaymentError:
    return PaymentError("BANK_LINE_ALREADY_MATCHED", "The line already has a match")


def _require_line(line_id: str) -> Record:
    upload_id, row = parse_line_id(line_id)
    response = get_table(_TABLE).get_item(Key=_key(upload_id, row), ConsistentRead=True)
    if "Item" not in response:
        raise _not_found()
    return response["Item"]


def _save(
    line: Record, actor: str, action: str, changes: Record, claims: list
) -> Record:
    """Replace the line that was read and move its claims, in one transaction."""
    item = {
        **line,
        **changes,
        "version": int(line["version"]) + 1,
        "history": line["history"]
        + [
            _history(
                action,
                actor,
                line["matchStatus"],
                changes["matchStatus"],
                targets=changes.get("matchedTo") or line.get("matchedTo") or None,
                reason=changes.get("reason"),
            )
        ],
    }
    put = {
        "Put": {
            "TableName": shared_table_name(_TABLE),
            "Item": _indexed(item),
            "ConditionExpression": "version = :read",
            "ExpressionAttributeValues": {":read": line["version"]},
        }
    }
    store.commit([put, *claims])
    audit.log_audit(f"BANK_LINE_{action}", actor, lineId=line["lineId"])
    return view(item)


def _target(value: Any) -> Record:
    if not isinstance(value, dict) or value.get("type") not in bank_targets.TYPES:
        raise ValidationError(
            f"targets need a type of: {', '.join(bank_targets.TYPES)}"
        )
    fields = {"type", "id"}
    if value["type"] != bank_targets.SETTLEMENT:
        fields |= {"tourId", "orderId"}
    if set(value) != fields:
        raise ValidationError(
            f"A {value['type']} target is {{ {', '.join(sorted(fields))} }}"
        )
    validate_id(value["id"], "id")
    if "tourId" in value:
        if not isinstance(value["tourId"], str):
            raise ValidationError("tourId must be text")
        validate_tour_id(value["tourId"])
        validate_id(value["orderId"], "orderId")
    return value


def validate_match(body: Dict[str, Any]) -> List[Record]:
    """``{targets[]}``: several only for offline attempts."""
    targets = body.get("targets")
    if set(body) != {"targets"} or not isinstance(targets, list):
        raise ValidationError("The body must be { targets }")
    if not 1 <= len(targets) <= MAX_TARGETS:
        raise ValidationError(f"targets must have 1-{MAX_TARGETS} entries")
    targets = [_target(value) for value in targets]
    if len(targets) > 1 and any(
        t["type"] != bank_targets.OFFLINE_ATTEMPT for t in targets
    ):
        raise ValidationError("Several targets are only for offline attempts")
    if len({(t["type"], t["id"]) for t in targets}) != len(targets):
        raise ValidationError("targets has the same entry twice")
    return targets


def match_line(line_id: str, targets: List[Record], actor: str) -> Record:
    """Match a line by hand, or confirm a suggestion. The amounts may differ."""
    line = _require_line(line_id)
    if line["matchStatus"] in HAS_MATCH:
        raise _already_matched()
    if line["matchStatus"] == IGNORED:
        raise store.state_changed()
    allowed = (
        (bank_targets.SETTLEMENT, bank_targets.OFFLINE_ATTEMPT)
        if line["creditPaise"]
        else (bank_targets.REFUND,)
    )
    if any(t["type"] not in allowed for t in targets):
        raise ValidationError(
            f"A {'credit' if line['creditPaise'] else 'debit'} matches "
            f"{' or '.join(allowed)}"
        )
    found = [bank_targets.require(t) for t in targets]
    if any(candidate["claimed"] for candidate in found):
        raise store.state_changed()

    matched_to = [bank_targets.reference_of(c) for c in found]
    result = _save(
        line,
        actor,
        "MATCHED",
        {
            "matchStatus": MANUAL,
            "matchedTo": matched_to,
            "suggestions": [],
            "expectedPaise": sum(c["amountPaise"] for c in found),
        },
        [bank_targets.claim_op(c, line_id) for c in found],
    )
    bank_targets.drop_suggested(line["suggestions"], kept=matched_to)
    return result


def unmatch_line(line_id: str, actor: str) -> Record:
    """Return a matched or ignored line to ``UNMATCHED``."""
    line = _require_line(line_id)
    if line["matchStatus"] not in (*HAS_MATCH, IGNORED):
        raise store.state_changed()
    return _save(
        line,
        actor,
        "UNMATCHED",
        {
            "matchStatus": UNMATCHED,
            "matchedTo": [],
            "suggestions": [],
            "expectedPaise": None,
            "reason": None,
        },
        [bank_targets.release_op(t, line_id) for t in line["matchedTo"]],
    )


def validate_ignore(body: Dict[str, Any]) -> str:
    """The required ``reason``."""
    reason = body.get("reason")
    if set(body) != {"reason"} or not isinstance(reason, str):
        raise ValidationError("The body must be { reason }")
    if not 1 <= len(reason.strip()) <= MAX_REASON_LENGTH:
        raise ValidationError(f"reason must be 1-{MAX_REASON_LENGTH} characters")
    return reason.strip()


def ignore_line(line_id: str, reason: str, actor: str) -> Record:
    """Set aside a line that has nothing to do with the tours' payments."""
    line = _require_line(line_id)
    if line["matchStatus"] not in (UNMATCHED, SUGGESTED):
        raise _already_matched()
    result = _save(
        line,
        actor,
        "IGNORED",
        {"matchStatus": IGNORED, "suggestions": [], "reason": reason},
        [],
    )
    bank_targets.drop_suggested(line["suggestions"])
    return result
