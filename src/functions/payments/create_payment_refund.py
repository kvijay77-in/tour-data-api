"""POST /v1/tours/{tourId}/payments/orders/{orderId}/refunds (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import idempotency, refunds
from foundation.api import (
    caller_id,
    json_body,
    order_id_of,
    payment_api_handler,
    tour_id_of,
)

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to refund the payment")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_REFUND)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    order_id = order_id_of(event)
    body = json_body(event)
    request = refunds.validate_request(body)
    actor = caller_id(event)

    status_code, data = idempotency.run(
        event,
        actor,
        {"operation": "REFUND", "tourId": tour_id, "orderId": order_id, "body": body},
        lambda: refunds.create_refund(tour_id, order_id, actor, request),
    )
    return success_response(data, status_code)
