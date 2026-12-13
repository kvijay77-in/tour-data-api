"""GET /v1/payments/me (PaymentsRiderApi): own orders across tours."""

import sys

from rbac import Permission, require_permission
from response import success_response
from validation import ValidationError

from foundation import identity, orders
from foundation.api import payment_api_handler

sys.path.insert(0, "/opt/python")

DEFAULT_LIMIT = 50
MAX_LIMIT = 100


def _limit(raw) -> int:
    if raw is None:
        return DEFAULT_LIMIT
    if not (raw.isdigit() and 1 <= int(raw) <= MAX_LIMIT):
        raise ValidationError(f"limit must be a number from 1 to {MAX_LIMIT}")
    return int(raw)


@payment_api_handler("Failed to list your payments")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_SELF)
    if deny:
        return deny

    query = event.get("queryStringParameters") or {}
    limit = _limit(query.get("limit"))
    profile_id = identity.require_profile_id(event)
    return success_response(
        orders.list_all_orders(event, profile_id, limit, query.get("nextToken"))
    )
