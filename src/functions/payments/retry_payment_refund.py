"""POST /v1/tours/{tourId}/payments/orders/{orderId}/refunds/{refundId}/retry
(PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import refunds
from foundation.api import (
    caller_id,
    order_id_of,
    path_id_of,
    payment_api_handler,
    tour_id_of,
)

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to retry the refund")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_REFUND)
    if deny:
        return deny

    return success_response(
        refunds.retry_refund(
            tour_id_of(event),
            order_id_of(event),
            path_id_of(event, "refundId"),
            caller_id(event),
        )
    )
