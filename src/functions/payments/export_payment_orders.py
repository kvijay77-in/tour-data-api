"""GET /v1/tours/{tourId}/payments/export (PaymentsMgmtApi): ``text/csv``."""

import sys

from rbac import Permission, require_permission

from foundation import reporting
from foundation.api import payment_api_handler, tour_id_of

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to export the payments")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_VIEW)
    if deny:
        return deny

    tour_id = tour_id_of(event)
    filters = reporting.filters_of(event.get("queryStringParameters") or {})
    return {
        "statusCode": 200,
        "headers": {
            "Content-Type": "text/csv; charset=utf-8",
            "Access-Control-Allow-Origin": "*",
        },
        "body": reporting.export_csv(tour_id, filters),
    }
