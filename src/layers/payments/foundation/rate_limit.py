"""Limit on order and attempt creation per rider (``RATE#`` counters)."""

import time

from dynamodb_utils import get_table

from foundation.errors import PaymentError


def check(profile_id: str, limit: int, window_minutes: int) -> None:
    """Count one creation; ``429`` beyond ``limit`` in the current window."""
    seconds = window_minutes * 60
    window = int(time.time()) // seconds * seconds
    response = get_table("PAYMENT_LOOKUP_TABLE").update_item(
        Key={"refKey": f"RATE#{profile_id}#{window}"},
        UpdateExpression="ADD #count :one SET expiresAt = :expires",
        ExpressionAttributeNames={"#count": "count"},
        ExpressionAttributeValues={":one": 1, ":expires": window + seconds + 60},
        ReturnValues="UPDATED_NEW",
    )
    if response["Attributes"]["count"] > limit:
        raise PaymentError(
            "PAYMENT_RATE_LIMITED",
            "Too many payment requests; try again in a few minutes",
            429,
            {"retryAfterSeconds": window + seconds - int(time.time())},
        )
