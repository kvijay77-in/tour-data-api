"""POST /v1/payments/bank-uploads (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import bank_uploads
from foundation.api import caller_id, json_body, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to create the bank upload")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_RECONCILE)
    if deny:
        return deny

    request = bank_uploads.validate_request(json_body(event))
    return success_response(bank_uploads.create_upload(request, caller_id(event)))
