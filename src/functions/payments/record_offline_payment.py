"""POST /v1/tours/{tourId}/payments/offline-payments (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import idempotency, offline
from foundation.api import caller_id, json_body, payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to record the offline payment")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    body = json_body(event)
    request = offline.validate_request(body)
    actor = caller_id(event)

    status_code, data = idempotency.run(
        event,
        actor,
        {"operation": "OFFLINE_PAYMENT", "tourId": tour_id, "body": body},
        lambda: offline.record_payment(tour_id, actor, request),
    )
    return success_response(data, status_code)
