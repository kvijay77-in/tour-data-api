"""GET /v1/payments/settlements (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import settlements
from foundation.api import limit_of, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to list the settlements")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_RECONCILE)
    if deny:
        return deny

    query = event.get("queryStringParameters") or {}
    return success_response(
        settlements.list_settlements(
            settlements.filters_of(query), limit_of(query), query.get("nextToken")
        )
    )
