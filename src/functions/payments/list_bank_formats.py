"""GET /v1/payments/bank-formats (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import bank_formats
from foundation.api import payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to list the bank formats")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_RECONCILE)
    if deny:
        return deny

    return success_response({"formats": bank_formats.list_formats()})
