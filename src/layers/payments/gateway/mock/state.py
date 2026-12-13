"""What the mock provider remembers, kept in ``PaymentLookup`` for 30 days.

``MOCK#<providerOrderRef>`` is a payment and ``MOCKREFUND#<providerRefundRef>`` a refund.
A record that moves money also has ``pendingShard`` = ``MOCKDAY#<date in IST>`` and
``nextCheckAt`` = when it succeeds, so one day's settlement is one ``PendingIndex`` query.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from dynamodb_utils import get_table

PAYMENT_PREFIX = "MOCK#"
REFUND_PREFIX = "MOCKREFUND#"
DAY_PREFIX = "MOCKDAY#"
RETENTION = timedelta(days=30)
IST = timezone(timedelta(hours=5, minutes=30))
_TABLE = "PAYMENT_LOOKUP_TABLE"
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def now_utc() -> datetime:
    """The current time, to the second."""
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(moment: datetime) -> str:
    """ISO 8601 UTC text of a time."""
    return moment.astimezone(timezone.utc).strftime(_TIME_FORMAT)


def from_iso(value: str) -> datetime:
    """The time of an ``iso`` text."""
    return datetime.strptime(value, _TIME_FORMAT).replace(tzinfo=timezone.utc)


def _plain(item: Dict[str, Any]) -> Dict[str, Any]:
    """DynamoDB returns numbers as ``Decimal``; the mock stores integers only."""
    return {k: int(v) if isinstance(v, Decimal) else v for k, v in item.items()}


def save(
    key: str, record: Dict[str, Any], succeeds_at: Optional[datetime] = None
) -> None:
    """Replace a record. ``succeeds_at`` puts it into that day's settlement."""
    item = {
        name: value
        for name, value in record.items()
        if name not in ("pendingShard", "nextCheckAt")
    }
    item["refKey"] = key
    item["expiresAt"] = int((now_utc() + RETENTION).timestamp())
    if succeeds_at:
        item["pendingShard"] = (
            DAY_PREFIX + succeeds_at.astimezone(IST).date().isoformat()
        )
        item["nextCheckAt"] = iso(succeeds_at)
    get_table(_TABLE).put_item(Item=item)


def load(key: str) -> Optional[Dict[str, Any]]:
    """A record, ``None`` when unknown or expired."""
    item = get_table(_TABLE).get_item(Key={"refKey": key}, ConsistentRead=True)
    return _plain(item["Item"]) if "Item" in item else None


def succeeded_on(day: date) -> List[Dict[str, Any]]:
    """Payments and refunds that have succeeded and whose day (IST) is ``day``."""
    query = {
        "IndexName": "PendingIndex",
        "KeyConditionExpression": "pendingShard = :shard AND nextCheckAt <= :now",
        "ExpressionAttributeValues": {
            ":shard": DAY_PREFIX + day.isoformat(),
            ":now": iso(now_utc()),
        },
    }
    records: List[Dict[str, Any]] = []
    while True:
        page = get_table(_TABLE).query(**query)
        records.extend(_plain(item) for item in page["Items"])
        if "LastEvaluatedKey" not in page:
            return records
        query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
