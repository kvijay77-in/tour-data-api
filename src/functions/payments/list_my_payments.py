"""GET /v1/payments/me (PaymentsRiderApi): own orders across tours."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import identity, orders
from foundation.api import limit_of, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to list your payments")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_SELF)
    if deny:
        return deny

    query = event.get("queryStringParameters") or {}
    limit = limit_of(query)
    profile_id = identity.require_profile_id(event)
    return success_response(
        orders.list_all_orders(event, profile_id, limit, query.get("nextToken"))
    )
