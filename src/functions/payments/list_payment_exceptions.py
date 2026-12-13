"""GET /v1/payments/exceptions (PaymentsMgmtApi)."""

import sys

from rbac import Permission, get_user_permissions, require_permission
from response import success_response

from foundation import exceptions
from foundation.api import limit_of, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to list the payment exceptions")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_VIEW)
    if deny:
        return deny

    query = event.get("queryStringParameters") or {}
    return success_response(
        exceptions.list_exceptions(
            exceptions.filters_of(query),
            limit_of(query),
            query.get("nextToken"),
            Permission.PAYMENT_RECONCILE in get_user_permissions(event),
        )
    )
