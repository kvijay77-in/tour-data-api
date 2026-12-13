"""GET /v1/tours/{tourId}/payments/orders/{orderId} (PaymentsRiderApi): own order."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import identity, orders
from foundation.api import order_id_of, payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to read the payment order")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_SELF)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    order_id = order_id_of(event)
    profile_id = identity.require_profile_id(event)
    return success_response({"order": orders.get_order(tour_id, profile_id, order_id)})
