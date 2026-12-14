"""Gateway settlements: fetch them once a day, match their lines, and read them.

``SETTLEMENT#<id>`` of ``PaymentReconciliation`` holds a ``META`` item and one ``LINE#``
item per payment or refund. ``META`` is written last, so a settlement is complete once it
is there, and fetching it again changes nothing.
"""

import json
import os
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import boto3

from dynamodb_utils import get_table, get_tour_table, query_items
from logger import get_logger
from models import utc_now_iso
from validation import ValidationError

from foundation import exceptions, jobs, lookup, paging, records, settings
from foundation.errors import PaymentError
from foundation.ids import new_id
from foundation.lookup import RETENTION
from foundation.models import RefundStatus
from integration.errors import ProviderNotConfigured, UnknownProvider
from integration.models import (
    GatewaySettlement,
    GatewaySettlementLine,
    SettlementLineType,
)
from integration.registry import ADAPTER_MODULES, adapter_for

logger = get_logger(__name__)

# The function's timeout: a run cannot hold the lock longer.
LEASE_SECONDS = 300
IST = timezone(timedelta(hours=5, minutes=30))
REPORT_PREFIX = "settlement-reports"

SETTLED = "SETTLED"
AMOUNT_MISMATCH = "AMOUNT_MISMATCH"
UNKNOWN = "UNKNOWN"
# How far the bank statement has confirmed a settlement.
BANK_STATUSES = ("UNMATCHED", "SUGGESTED", "MATCHED")

_FIELDS = (
    "settlementId",
    "provider",
    "providerRef",
    "utr",
    "date",
    "grossPaise",
    "feesPaise",
    "taxPaise",
    "netPaise",
    "bankMatchStatus",
)
_LINE_FIELDS = (
    "type",
    "providerRef",
    "tourId",
    "orderId",
    "attemptId",
    "grossPaise",
    "feePaise",
    "taxPaise",
    "netPaise",
    "result",
)
_TABLE = "PAYMENT_RECONCILIATION_TABLE"
_clients: Dict[str, Any] = {}

Record = Dict[str, Any]


def _s3():
    if "s3" not in _clients:
        _clients["s3"] = boto3.client("s3")
    return _clients["s3"]


def _key(settlement_id: str, sk: str) -> Dict[str, str]:
    return {"pk": f"SETTLEMENT#{settlement_id}", "sk": sk}


def _expires_at() -> int:
    return int((datetime.now(timezone.utc) + RETENTION).timestamp())


# ----------------------------------------------------------------------------
# Matching
# ----------------------------------------------------------------------------


def _record_of(provider: str, line: GatewaySettlementLine):
    """``(reference, attempt or refund)`` the line is about; ``None`` when unknown."""
    if line.type == SettlementLineType.PAYMENT:
        reference = lookup.provider_txn(provider, line.providerRef)
        sk = reference and f"ATTEMPT#{reference['attemptId']}"
    else:
        reference = lookup.provider_refund(provider, line.providerRef)
        sk = reference and f"REFUND#{reference['refundId']}"
    if not reference:
        return None, None
    record = records.get_record(reference["tourId"], reference["orderId"], sk)
    return reference, record


def _mark_settled(tour_id: str, record: Record, settlement_id: str, result: str):
    get_tour_table("Payment", tour_id).update_item(
        Key={"orderId": record["orderId"], "sk": record["sk"]},
        UpdateExpression="SET settlementId = :id, settlementStatus = :status",
        ConditionExpression="attribute_exists(orderId)",
        ExpressionAttributeValues={":id": settlement_id, ":status": result},
    )


def _match(provider: str, settlement_id: str, line: GatewaySettlementLine) -> Record:
    """The stored line. A line that does not fit the platform's records is raised."""
    reference, record = _record_of(provider, line)
    reference = reference or {}
    tour_id, order_id = reference.get("tourId"), reference.get("orderId")
    refund = line.type == SettlementLineType.REFUND

    if not record:
        result, kind = UNKNOWN, exceptions.SETTLEMENT_UNKNOWN
    else:
        # Refund lines are negative.
        if abs(line.grossPaise) != int(record["amountPaise"]):
            result, kind = AMOUNT_MISMATCH, exceptions.SETTLEMENT_MISMATCH
        else:
            result, kind = SETTLED, None
        # Money sent back although the platform holds the refund as failed.
        if refund and record["refundStatus"] == RefundStatus.FAILED.value:
            kind = exceptions.SETTLEMENT_MISMATCH
        _mark_settled(tour_id, record, settlement_id, result)
        if not refund:
            lookup.settlement_listed(reference["attemptId"])

    if kind:
        ids = {"settlementId": settlement_id, "providerRef": line.providerRef}
        for name in ("attemptId", "refundId"):
            if reference.get(name):
                ids[name] = reference[name]
        exceptions.raise_exception(
            kind, tour_id, order_id, f"{settlement_id}#{line.providerRef}", ids
        )

    item = {
        **asdict(line),
        "type": line.type.value,
        "tourId": tour_id,
        "orderId": order_id,
        "attemptId": reference.get("attemptId"),
        "result": result,
    }
    return {name: value for name, value in item.items() if value is not None}


def _store(settlement: GatewaySettlement) -> None:
    provider = settlement.provider
    settlement_id = lookup.settlement_id(
        provider, settlement.providerSettlementRef, new_id("stl")
    )
    table = get_table(_TABLE)
    if "Item" in table.get_item(Key=_key(settlement_id, "META"), ConsistentRead=True):
        return

    for number, line in enumerate(settlement.lines, start=1):
        table.put_item(
            Item={
                **_key(settlement_id, f"LINE#{number:05d}"),
                **_match(provider, settlement_id, line),
                "expiresAt": _expires_at(),
            }
        )
    day = settlement.settlementDate.isoformat()
    meta = {
        **_key(settlement_id, "META"),
        "gsi1pk": "SETTLEMENT#UNMATCHED",
        "gsi1sk": day,
        "settlementId": settlement_id,
        "provider": provider,
        "providerRef": settlement.providerSettlementRef,
        "utr": settlement.utr,
        "date": day,
        "grossPaise": settlement.grossPaise,
        "feesPaise": settlement.feesPaise,
        "taxPaise": settlement.taxPaise,
        "netPaise": settlement.netPaise,
        "bankMatchStatus": "UNMATCHED",
        "createdAt": utc_now_iso(),
        "expiresAt": _expires_at(),
    }
    table.put_item(Item={k: v for k, v in meta.items() if v is not None})


# ----------------------------------------------------------------------------
# Fetch
# ----------------------------------------------------------------------------


def _save_report(provider: str, day: date, found: List[GatewaySettlement]) -> None:
    """The provider's answer as received, for audit."""
    _s3().put_object(
        Bucket=os.environ["PAYMENTS_DATA_BUCKET"],
        Key=f"{REPORT_PREFIX}/{provider}/{day.isoformat()}.json",
        Body=json.dumps([asdict(item) for item in found], default=str).encode(),
        ContentType="application/json",
    )


def _fetch(provider: str, days: List[date]) -> bool:
    """Store a provider's settlements of the days; ``False`` when it failed."""
    try:
        adapter = adapter_for(provider)
        for day in days:
            found = adapter.fetch_settlements(day)
            if found:
                _save_report(provider, day, found)
            for settlement in found:
                _store(settlement)
    except (UnknownProvider, ProviderNotConfigured):
        # Not available in this environment, or never set up: it has no settlements.
        return True
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.error(
            "Settlement fetch failed: provider=%s error=%s",
            provider,
            type(error).__name__,
        )
        return False
    return True


def _raise_missing(after_days: int) -> None:
    """Successes that no settlement listed in time."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=after_days)
    for item in lookup.work_items(
        lookup.SETTLEMENT_SHARD, until=cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
    ):
        exceptions.raise_exception(
            exceptions.SETTLEMENT_MISSING,
            item["tourId"],
            item["orderId"],
            item["attemptId"],
            {"attemptId": item["attemptId"]},
        )
        lookup.remove_work(item["refKey"])


def run() -> bool:
    """Today's fetch (IST). ``False`` when it is too early, done or already running.

    Yesterday is read again, for settlements a provider published after that run.
    """
    config = settings.get_settings()
    now = datetime.now(IST)
    if now.hour < config["settlementFetchHourIst"]:
        return False
    today = now.date()
    job = f"SETTLEMENT#{today.isoformat()}"
    if not jobs.start_once(job, LEASE_SECONDS):
        return False

    days = [today - timedelta(days=1), today]
    try:
        # Every registered provider: attempts keep the provider they were made with.
        fetched = [_fetch(provider, days) for provider in ADAPTER_MODULES]
        if not all(fetched):
            # Missing successes are judged only when every report was read.
            raise RuntimeError("A settlement report could not be fetched")
        _raise_missing(config["settlementMissingAfterDays"])
    except Exception:
        jobs.release(job)
        raise
    jobs.complete(job)
    return True


# ----------------------------------------------------------------------------
# Reads
# ----------------------------------------------------------------------------


def filters_of(query: Dict[str, str]) -> Dict[str, str]:
    """The validated ``from``, ``to`` (dates) and bank match ``status``."""
    found = {name: query[name] for name in ("from", "to", "status") if query.get(name)}
    for name in ("from", "to"):
        if name in found:
            try:
                valid = date.fromisoformat(found[name]).isoformat() == found[name]
            except ValueError:
                valid = False
            if not valid:
                raise ValidationError(f"{name} must be a date (YYYY-MM-DD)")
    if found.get("from", "") > found.get("to", "9999"):
        raise ValidationError("from must not be after to")
    if "status" in found and found["status"] not in BANK_STATUSES:
        raise ValidationError(f"status must be one of: {', '.join(BANK_STATUSES)}")
    return found


def _view(item: Record, fields=_FIELDS) -> Record:
    return {field: item.get(field) for field in fields}


def list_settlements(
    filters: Dict[str, str], limit: int, next_token: Optional[str]
) -> Dict[str, Any]:
    """``{settlements, nextToken}``, the latest settlement date first."""
    after = paging.decode_token(next_token)
    statuses = [filters["status"]] if "status" in filters else BANK_STATUSES
    found: List[Record] = []
    for status in statuses:
        found += query_items(
            _TABLE,
            key_condition_expression="gsi1pk = :partition "
            "AND gsi1sk BETWEEN :from AND :to",
            expression_values={
                ":partition": f"SETTLEMENT#{status}",
                ":from": filters.get("from", "0000-00-00"),
                ":to": filters.get("to", "9999-99-99"),
            },
            index_name="TypeStatusIndex",
        )
    # Paged by settlement date rather than by when it was fetched.
    keyed = [{**item, "createdAt": item["date"]} for item in found]
    page, token = paging.page(
        paging.newest_first(keyed, "settlementId"),
        limit,
        after,
        id_field="settlementId",
    )
    return {"settlements": [_view(item) for item in page], "nextToken": token}


def get_settlement(settlement_id: str) -> Record:
    """A settlement with its lines."""
    items = query_items(
        _TABLE,
        key_condition_expression="pk = :pk",
        expression_values={":pk": f"SETTLEMENT#{settlement_id}"},
    )
    meta = next((item for item in items if item["sk"] == "META"), None)
    if not meta:
        raise PaymentError("SETTLEMENT_NOT_FOUND", "Settlement not found", 404)
    lines = sorted(
        (item for item in items if item["sk"].startswith("LINE#")),
        key=lambda item: item["sk"],
    )
    return {**_view(meta), "lines": [_view(line, _LINE_FIELDS) for line in lines]}
