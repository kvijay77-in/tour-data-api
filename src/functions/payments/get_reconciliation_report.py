"""GET /v1/payments/reconciliation/report (PaymentsMgmtApi): JSON or ``text/csv``."""

import sys

from rbac import Permission, require_permission
from response import success_response

from foundation import bank_report
from foundation.api import payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to get the reconciliation report")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_RECONCILE)
    if deny:
        return deny

    query = bank_report.filters_of(event.get("queryStringParameters") or {})
    if query["format"] == "json":
        return success_response(bank_report.report(query["from"], query["to"]))
    return {
        "statusCode": 200,
        "headers": {
            "Content-Type": "text/csv; charset=utf-8",
            "Access-Control-Allow-Origin": "*",
        },
        "body": bank_report.export_csv(query["from"], query["to"]),
    }
