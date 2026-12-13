"""GET /v1/payments/merchant (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import settings
from foundation.api import payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to retrieve merchant details")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny
    return success_response(settings.merchant_view())
