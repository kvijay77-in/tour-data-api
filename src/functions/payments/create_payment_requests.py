"""POST /v1/tours/{tourId}/payments/requests (PaymentsMgmtApi).

The stored idempotent result leaves out ``notes``, which the request repeats: with it,
200 orders could exceed DynamoDB's item size.
"""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import idempotency, payment_requests
from foundation.api import caller_id, json_body, payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to request the payment")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    body = json_body(event)
    request = payment_requests.validate_request(body)
    actor = caller_id(event)

    def create():
        key = idempotency.require_key(event)
        orders = payment_requests.create_requests(tour_id, actor, key, request)
        return 201, {"orders": [{**order, "notes": None} for order in orders]}

    status_code, data = idempotency.run(
        event,
        actor,
        {"operation": "CREATE_REQUESTS", "tourId": tour_id, "body": body},
        create,
    )
    orders = [{**order, "notes": request["notes"]} for order in data["orders"]]
    return success_response({"orders": orders}, status_code)
