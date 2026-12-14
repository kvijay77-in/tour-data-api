"""GET /v1/payments/bank-uploads/{uploadId} (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import bank_uploads
from foundation.api import path_id_of, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to get the bank upload")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_RECONCILE)
    if deny:
        return deny

    return success_response(bank_uploads.get_upload(path_id_of(event, "uploadId")))
