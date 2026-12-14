"""POST /v1/payments/bank-lines/{lineId}/match (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import bank_lines
from foundation.api import caller_id, json_body, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to match the bank line")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_RECONCILE)
    if deny:
        return deny

    line_id = (event.get("pathParameters") or {}).get("lineId")
    targets = bank_lines.validate_match(json_body(event))
    line = bank_lines.match_line(line_id, targets, caller_id(event))
    return success_response({"line": line})
