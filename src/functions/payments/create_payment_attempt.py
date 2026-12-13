"""POST /v1/tours/{tourId}/payments/orders/{orderId}/attempts (PaymentsRiderApi).

Pays a payment request, or retries an order.
"""

import sys

from rbac import Permission, require_permission
from response import success_response
from validation import ValidationError

from foundation import idempotency, identity, orders
from foundation.api import json_body, order_id_of, payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to start the payment")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_SELF)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    order_id = order_id_of(event)
    if json_body(event):
        raise ValidationError("This request has no body")
    profile_id = identity.require_profile_id(event)

    status_code, data = idempotency.run(
        event,
        profile_id,
        {"operation": "CREATE_ATTEMPT", "tourId": tour_id, "orderId": order_id},
        lambda: orders.create_attempt(event, tour_id, profile_id, order_id),
    )
    return success_response(data, status_code)
