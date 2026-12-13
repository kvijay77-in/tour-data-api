"""POST /v1/tours/{tourId}/payments/requests/{orderId}/cancel (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import payment_requests
from foundation.api import (
    caller_id,
    json_body,
    order_id_of,
    payment_api_handler,
    tour_id_of,
)

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to cancel the payment request")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    order_id = order_id_of(event)
    reason = payment_requests.validate_cancel(json_body(event))
    order = payment_requests.cancel_request(tour_id, order_id, caller_id(event), reason)
    return success_response({"order": order})
