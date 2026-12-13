"""POST /v1/payments/exceptions/{exceptionId}/resolve (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import exceptions
from foundation.api import caller_id, json_body, path_id_of, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to resolve the payment exception")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny

    identifier = path_id_of(event, "exceptionId")
    note = exceptions.validate_resolution(json_body(event))
    exception = exceptions.resolve(identifier, note, caller_id(event))
    return success_response({"exception": exception})
