"""What a bank statement line can be matched to, and the claim of each by one line.

A settlement is its ``META`` item. An offline bank transfer and a refund made outside
the gateway get an ``EXPECTED#`` item when they are recorded, so matching reads no tour
table and works after a tour is archived. A claim is a condition on that item, so one
target is never matched by two lines.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from botocore.exceptions import ClientError

from dynamodb_utils import get_table, query_items, shared_table_name

from foundation.errors import PaymentError
from foundation.lookup import RETENTION
from foundation.store import Operation

SETTLEMENT = "SETTLEMENT"
OFFLINE_ATTEMPT = "OFFLINE_ATTEMPT"
REFUND = "REFUND"
TYPES = (SETTLEMENT, OFFLINE_ATTEMPT, REFUND)

_TABLE = "PAYMENT_RECONCILIATION_TABLE"
_OPEN = "EXPECTED#OPEN"
_MATCHED = "EXPECTED#MATCHED"

Record = Dict[str, Any]


def _key(target_type: str, target_id: str) -> Dict[str, str]:
    prefix = "SETTLEMENT" if target_type == SETTLEMENT else f"EXPECTED#{target_type}"
    return {"pk": f"{prefix}#{target_id}", "sk": "META"}


def _expected_op(
    target_type: str,
    target_id: str,
    tour_id: str,
    order_id: str,
    amount_paise: int,
    day: str,
    reference: str,
) -> Operation:
    expires_at = int((datetime.now(timezone.utc) + RETENTION).timestamp())
    return {
        "Put": {
            "TableName": shared_table_name(_TABLE),
            "Item": {
                **_key(target_type, target_id),
                "gsi1pk": _OPEN,
                "gsi1sk": day,
                "type": target_type,
                "targetId": target_id,
                "tourId": tour_id,
                "orderId": order_id,
                "amountPaise": amount_paise,
                "date": day,
                "reference": reference,
                "expiresAt": expires_at,
            },
        }
    }


def offline_op(tour_id: str, attempt: Record) -> Operation:
    """``EXPECTED#`` of a bank transfer recorded by staff, for its transaction."""
    return _expected_op(
        OFFLINE_ATTEMPT,
        attempt["attemptId"],
        tour_id,
        attempt["orderId"],
        int(attempt["amountPaise"]),
        attempt["paidOn"],
        attempt["offlineReference"],
    )


def refund_op(tour_id: str, refund: Record) -> Operation:
    """``EXPECTED#`` of a refund made outside the gateway, for its transaction."""
    return _expected_op(
        REFUND,
        refund["refundId"],
        tour_id,
        refund["orderId"],
        int(refund["amountPaise"]),
        refund["createdAt"][:10],
        refund["reference"],
    )


def _candidate(item: Record) -> Record:
    """A stored target, as the matching rules see it."""
    if item["pk"].startswith("SETTLEMENT#"):
        references = (item.get("utr"), item.get("providerRef"), item["settlementId"])
        return {
            "type": SETTLEMENT,
            "id": item["settlementId"],
            "amountPaise": int(item["netPaise"]),
            "date": item["date"],
            "references": [value for value in references if value],
            "claimed": "bankLineId" in item,
        }
    return {
        "type": item["type"],
        "id": item["targetId"],
        "tourId": item["tourId"],
        "orderId": item["orderId"],
        "amountPaise": int(item["amountPaise"]),
        "date": item["date"],
        "references": [item["reference"]],
        "claimed": "bankLineId" in item,
    }


def reference_of(candidate: Record) -> Record:
    """The candidate as a line names it."""
    names = ("type", "id", "tourId", "orderId")
    return {name: candidate[name] for name in names if name in candidate}


def _index(partition: str, first: str, last: str) -> List[Record]:
    return query_items(
        _TABLE,
        key_condition_expression="gsi1pk = :partition "
        "AND gsi1sk BETWEEN :first AND :last",
        expression_values={":partition": partition, ":first": first, ":last": last},
        index_name="TypeStatusIndex",
    )


def open_candidates(first_day: str, last_day: str) -> List[Record]:
    """Unmatched targets: the settlements of the days, and every offline transfer and
    outside refund, because a reference matches them whatever their date.
    """
    items: List[Record] = []
    for status in ("UNMATCHED", "SUGGESTED"):
        items += _index(f"SETTLEMENT#{status}", first_day, last_day)
    items += _index(_OPEN, "0000-00-00", "9999-99-99")
    return sorted(map(_candidate, items), key=lambda c: (c["date"], c["id"]))


def require(target: Record) -> Record:
    """The candidate a line names; ``404`` when there is no such target."""
    item = get_table(_TABLE).get_item(
        Key=_key(target["type"], target["id"]), ConsistentRead=True
    )
    found = item.get("Item")
    if target["type"] == SETTLEMENT:
        if found:
            return _candidate(found)
        raise PaymentError("SETTLEMENT_NOT_FOUND", "Settlement not found", 404)
    if found and (found["tourId"], found["orderId"]) == (
        target["tourId"],
        target["orderId"],
    ):
        return _candidate(found)
    if target["type"] == REFUND:
        raise PaymentError(
            "PAYMENT_REFUND_NOT_FOUND", "No refund made outside the gateway", 404
        )
    raise PaymentError(
        "PAYMENT_ORDER_NOT_FOUND", "No bank-transfer payment with these IDs", 404
    )


def _update(
    target: Record,
    expression: str,
    condition: str,
    values: Record,
) -> Operation:
    return {
        "Update": {
            "TableName": shared_table_name(_TABLE),
            "Key": _key(target["type"], target["id"]),
            "UpdateExpression": expression,
            "ConditionExpression": condition,
            "ExpressionAttributeValues": values,
        }
    }


def claim_op(target: Record, line_id: str) -> Operation:
    """Give the target to a line; fails when another line has it."""
    values = {":line": line_id}
    if target["type"] == SETTLEMENT:
        expression = (
            "SET bankLineId = :line, bankMatchStatus = :matched, gsi1pk = :partition"
        )
        values.update({":matched": "MATCHED", ":partition": "SETTLEMENT#MATCHED"})
    else:
        expression = "SET bankLineId = :line, gsi1pk = :partition"
        values[":partition"] = _MATCHED
    return _update(
        target,
        expression,
        "attribute_exists(pk) AND attribute_not_exists(bankLineId)",
        values,
    )


def release_op(target: Record, line_id: str) -> Operation:
    """Take the target back from the line that has it."""
    values = {":line": line_id}
    if target["type"] == SETTLEMENT:
        expression = (
            "SET bankMatchStatus = :unmatched, gsi1pk = :partition REMOVE bankLineId"
        )
        values.update({":unmatched": "UNMATCHED", ":partition": "SETTLEMENT#UNMATCHED"})
    else:
        expression = "SET gsi1pk = :partition REMOVE bankLineId"
        values[":partition"] = _OPEN
    return _update(target, expression, "bankLineId = :line", values)


def _move_settlement(settlement_id: str, current: str, target: str) -> None:
    try:
        get_table(_TABLE).update_item(
            Key=_key(SETTLEMENT, settlement_id),
            UpdateExpression="SET bankMatchStatus = :target, gsi1pk = :partition",
            ConditionExpression="bankMatchStatus = :current",
            ExpressionAttributeValues={
                ":current": current,
                ":target": target,
                ":partition": f"SETTLEMENT#{target}",
            },
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def mark_suggested(targets: List[Record]) -> None:
    """A settlement a line suggests shows as ``SUGGESTED``."""
    for target in targets:
        if target["type"] == SETTLEMENT:
            _move_settlement(target["id"], "UNMATCHED", "SUGGESTED")


def drop_suggested(targets: List[Record], kept: Optional[List[Record]] = None) -> None:
    """A line no longer suggests these settlements, except the ones it kept."""
    taken = {(t["type"], t["id"]) for t in kept or []}
    for target in targets:
        if target["type"] == SETTLEMENT and (SETTLEMENT, target["id"]) not in taken:
            _move_settlement(target["id"], "SUGGESTED", "UNMATCHED")
