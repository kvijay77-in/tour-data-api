"""``Idempotency-Key`` handling of the POSTs that create something (``IDEM#`` items).

The first successful result is stored for 24 hours and returned to repeats. A failed
request releases the key, so the client can retry with it.
"""

import hashlib
import json
import re
import time
from typing import Any, Callable, Dict, Tuple

from botocore.exceptions import ClientError

from dynamodb_utils import get_table
from response import DecimalEncoder

from foundation.errors import PaymentError
from foundation.store import state_changed

HEADER = "idempotency-key"
TTL_SECONDS = 24 * 60 * 60
# Longer than the function timeout: an older unfinished reservation was abandoned.
LEASE_SECONDS = 60
_UUID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)

Result = Tuple[int, Dict[str, Any]]


def require_key(event: Dict[str, Any]) -> str:
    """The request's ``Idempotency-Key`` (a UUID)."""
    headers = {
        name.lower(): value for name, value in (event.get("headers") or {}).items()
    }
    key = headers.get(HEADER) or ""
    if not _UUID.fullmatch(key):
        raise PaymentError(
            "IDEMPOTENCY_KEY_REQUIRED",
            "The Idempotency-Key header must be a UUID",
            400,
        )
    return key.lower()


def _reserve(table, ref_key: str, fingerprint: str) -> bool:
    now = int(time.time())
    try:
        table.put_item(
            Item={
                "refKey": ref_key,
                "fingerprint": fingerprint,
                "leaseUntil": now + LEASE_SECONDS,
                "expiresAt": now + TTL_SECONDS,
            },
            # TTL removes expired items late, so they count as absent.
            ConditionExpression=(
                "attribute_not_exists(refKey) OR expiresAt < :now OR "
                "(attribute_not_exists(#result) AND leaseUntil < :now "
                "AND fingerprint = :fingerprint)"
            ),
            ExpressionAttributeNames={"#result": "result"},
            ExpressionAttributeValues={":now": now, ":fingerprint": fingerprint},
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return False
    return True


def _stored_result(table, ref_key: str, fingerprint: str) -> Result:
    item = table.get_item(Key={"refKey": ref_key}, ConsistentRead=True).get("Item")
    if item and item["fingerprint"] != fingerprint:
        raise PaymentError(
            "IDEMPOTENCY_KEY_REUSED",
            "This Idempotency-Key was used for a different request",
            422,
        )
    if not item or "result" not in item:
        # The first request is still running.
        raise state_changed()
    return int(item["statusCode"]), json.loads(item["result"])


def run(
    event: Dict[str, Any],
    profile_id: str,
    request: Dict[str, Any],
    action: Callable[[], Result],
) -> Result:
    """Run ``action`` once per caller and key.

    ``request`` is everything that identifies the request (operation, path values and
    body); the same key with a different one is rejected.
    """
    ref_key = f"IDEM#{profile_id}#{require_key(event)}"
    fingerprint = hashlib.sha256(
        json.dumps(request, sort_keys=True).encode()
    ).hexdigest()
    table = get_table("PAYMENT_LOOKUP_TABLE")
    if not _reserve(table, ref_key, fingerprint):
        return _stored_result(table, ref_key, fingerprint)

    try:
        status_code, data = action()
    except Exception:
        table.delete_item(Key={"refKey": ref_key})
        raise

    table.update_item(
        Key={"refKey": ref_key},
        UpdateExpression="SET #result = :result, statusCode = :code REMOVE leaseUntil",
        ExpressionAttributeNames={"#result": "result"},
        ExpressionAttributeValues={
            ":result": json.dumps(data, cls=DecimalEncoder),
            ":code": status_code,
        },
    )
    return status_code, data
