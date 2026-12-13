"""PUT /v1/payments/settings (PaymentsMgmtApi): partial, audited update."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import settings
from foundation.api import caller_id, json_body, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to update payment settings")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny
    return success_response(
        settings.update_settings(json_body(event), caller_id(event))
    )
