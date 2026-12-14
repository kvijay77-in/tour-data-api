"""``JOB#`` locks of the scheduled jobs, so two runs never work at the same time.

A lock is leased: a run that stops without releasing it is replaced once the lease ends.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from botocore.exceptions import ClientError

from dynamodb_utils import get_table

# A scheduler does not start exactly on the minute.
SCHEDULE_TOLERANCE_SECONDS = 30
_RETENTION = timedelta(days=30)
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _iso(moment: datetime) -> str:
    return moment.strftime(_TIME_FORMAT)


def _key(name: str) -> Dict[str, str]:
    return {"refKey": f"JOB#{name}"}


def _take(
    name: str, lease_seconds: int, condition: str, values: Dict[str, Any]
) -> bool:
    now = datetime.now(timezone.utc)
    try:
        get_table("PAYMENT_LOOKUP_TABLE").put_item(
            Item={
                **_key(name),
                "startedAt": _iso(now),
                "lockedUntil": _iso(now + timedelta(seconds=lease_seconds)),
                "expiresAt": int((now + _RETENTION).timestamp()),
            },
            ConditionExpression=f"attribute_not_exists(refKey) OR ({condition})",
            ExpressionAttributeValues={**values, ":now": _iso(now)},
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return False
    return True


def start_if_due(name: str, interval_minutes: int, lease_seconds: int) -> bool:
    """Lock a repeating job whose last run started ``interval_minutes`` ago."""
    since = timedelta(minutes=interval_minutes, seconds=-SCHEDULE_TOLERANCE_SECONDS)
    return _take(
        name,
        lease_seconds,
        "startedAt <= :due AND lockedUntil <= :now",
        {":due": _iso(datetime.now(timezone.utc) - since)},
    )


def start_once(name: str, lease_seconds: int) -> bool:
    """Lock a job that has not been completed and is not running."""
    return _take(
        name,
        lease_seconds,
        "attribute_not_exists(completedAt) AND lockedUntil <= :now",
        {},
    )


def _set(name: str, attribute: str) -> None:
    get_table("PAYMENT_LOOKUP_TABLE").update_item(
        Key=_key(name),
        UpdateExpression=f"SET {attribute} = :now",
        ExpressionAttributeValues={":now": _iso(datetime.now(timezone.utc))},
    )


def release(name: str) -> None:
    """The run is over; the next one may start."""
    _set(name, "lockedUntil")


def complete(name: str) -> None:
    """A ``start_once`` job is done and does not run again."""
    _set(name, "completedAt")
