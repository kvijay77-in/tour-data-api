"""GET /v1/tours/{tourId}/payments/orders/{orderId} (PaymentsMgmtApi): details."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import reporting
from foundation.api import order_id_of, payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to read the payment order")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_VIEW)
    if deny:
        return deny

    order = reporting.order_details(tour_id_of(event), order_id_of(event))
    return success_response({"order": order})
