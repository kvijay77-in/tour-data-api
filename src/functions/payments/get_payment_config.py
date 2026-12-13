"""GET /v1/payments/config (PaymentsRiderApi and PaymentsMgmtApi).

Any signed-in user; the API's JWT authorizer is the only check.
"""

import sys

from response import success_response

from foundation import settings
from foundation.api import payment_api_handler

sys.path.insert(0, "/opt/python")


@payment_api_handler("Failed to retrieve payment config")
def lambda_handler(event, context):
    return success_response(settings.payment_config())
