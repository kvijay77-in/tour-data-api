"""GET /v1/payments/settlements/{settlementId} (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import settlements
from foundation.api import path_id_of, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to read the settlement")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_RECONCILE)
    if deny:
        return deny

    settlement = settlements.get_settlement(path_id_of(event, "settlementId"))
    return success_response({"settlement": settlement})
