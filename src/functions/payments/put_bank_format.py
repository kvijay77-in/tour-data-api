"""PUT /v1/payments/bank-formats/{formatId} (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import bank_formats
from foundation.api import caller_id, json_body, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to save the bank format")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_RECONCILE)
    if deny:
        return deny

    format_id = bank_formats.validate_format_id(
        (event.get("pathParameters") or {}).get("formatId")
    )
    fmt = bank_formats.save_format(format_id, json_body(event), caller_id(event))
    return success_response({"format": fmt})
