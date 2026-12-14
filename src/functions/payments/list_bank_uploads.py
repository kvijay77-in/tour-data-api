"""GET /v1/payments/bank-uploads (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import bank_uploads
from foundation.api import limit_of, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to list the bank uploads")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_RECONCILE)
    if deny:
        return deny

    query = event.get("queryStringParameters") or {}
    return success_response(
        bank_uploads.list_uploads(limit_of(query), query.get("nextToken"))
    )
