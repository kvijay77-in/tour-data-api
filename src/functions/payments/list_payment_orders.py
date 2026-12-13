"""GET /v1/tours/{tourId}/payments/orders (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import reporting
from foundation.api import limit_of, payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to list the payment orders")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_VIEW)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    query = event.get("queryStringParameters") or {}
    return success_response(
        reporting.list_orders(
            tour_id,
            reporting.filters_of(query),
            limit_of(query),
            query.get("nextToken"),
        )
    )
