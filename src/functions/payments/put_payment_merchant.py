"""PUT /v1/payments/merchant (PaymentsMgmtApi): partial, audited update.

The request body is never logged: it holds contact and account details.
"""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import settings
from foundation.api import caller_id, json_body, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to update merchant details")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny
    return success_response(
        settings.update_merchant(json_body(event), caller_id(event))
    )
