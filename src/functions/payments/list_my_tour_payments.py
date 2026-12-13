"""GET /v1/tours/{tourId}/payments/me (PaymentsRiderApi): own orders of a tour."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import identity, orders
from foundation.api import payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to list your payments")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_SELF)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    profile_id = identity.require_profile_id(event)
    return success_response(
        {"orders": orders.list_tour_orders(event, tour_id, profile_id)}
    )
