"""GET /v1/tours/{tourId}/payments/summary (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import reporting
from foundation.api import payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to read the payment summary")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_VIEW)
    if deny:
        return deny

    return success_response(reporting.summary(tour_id_of(event)))
