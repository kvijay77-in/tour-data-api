"""POST /v1/tours/{tourId}/payments/reminders (PaymentsMgmtApi)."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import reminders
from foundation.api import caller_id, json_body, payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to send the payment reminder")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    request = reminders.validate_reminder(json_body(event))
    return success_response(reminders.send_reminder(tour_id, caller_id(event), request))
