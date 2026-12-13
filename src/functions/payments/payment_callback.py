"""POST /v1/payments/callbacks/{provider} (PaymentCallbackApi, no authorizer).

The provider's signature is checked before the body has any effect. ``200`` is returned
only after the changes are stored; otherwise the provider repeats the callback.
"""

import base64
import sys

from logger import get_logger
from response import error_response, internal_error_response, success_response

from foundation import callbacks, metrics
from foundation.api import payment_api_handler
from foundation.errors import PaymentError
from integration.callbacks import verify_and_parse
from integration.errors import InvalidSignature

sys.path.insert(0, "/opt/python")

logger = get_logger(__name__)

MAX_BODY_BYTES = 64 * 1024


def _raw_body(event) -> bytes:
    """The bytes the provider signed."""
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body)
    return body.encode()


@payment_api_handler("Failed to process the callback")
def lambda_handler(event, context):
    provider = (event.get("pathParameters") or {}).get("provider") or ""
    raw_body = _raw_body(event)
    if len(raw_body) > MAX_BODY_BYTES:
        return error_response("PAYLOAD_TOO_LARGE", "The body is too large", 413)

    try:
        events = verify_and_parse(provider, event.get("headers"), raw_body)
    except InvalidSignature:
        logger.warning("Payment callback signature rejected: provider=%r", provider)
        metrics.count(metrics.CALLBACK_SIGNATURE_FAILURE)
        raise

    try:
        callbacks.handle(provider, events)
    except PaymentError as error:
        # A verified callback that could not be applied must be sent again.
        logger.error(
            "Payment callback not applied: provider=%r code=%s", provider, error.code
        )
        return internal_error_response("Failed to process the callback")
    return success_response({})
