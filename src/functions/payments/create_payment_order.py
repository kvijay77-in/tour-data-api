"""POST /v1/tours/{tourId}/payments/orders (PaymentsRiderApi): pay for an activity."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import idempotency, identity, orders
from foundation.api import json_body, payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to create the payment order")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_SELF)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    body = json_body(event)
    orders.validate_activity_request(body)
    profile_id = identity.require_profile_id(event)

    status_code, data = idempotency.run(
        event,
        profile_id,
        {"operation": "CREATE_ORDER", "tourId": tour_id, "body": body},
        lambda: orders.create_activity_order(event, tour_id, profile_id, body),
    )
    return success_response(data, status_code)
