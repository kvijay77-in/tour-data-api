"""PUT /v1/tours/{tourId}/payments/enabled (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response
from validation import ValidationError, validate_tour_id

from foundation import settings
from foundation.api import caller_id, json_body, payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to update tour payments")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny

    tour_id = (event.get("pathParameters") or {}).get("tourId") or ""
    validate_tour_id(tour_id)

    body = json_body(event)
    if set(body) != {"enabled"} or not isinstance(body["enabled"], bool):
        raise ValidationError("The body must be { enabled: boolean }")

    return success_response(
        settings.set_tour_payments_enabled(tour_id, body["enabled"], caller_id(event))
    )
