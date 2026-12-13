"""Make a mock payment end as chosen, and send the signed callback a provider would.

The callback goes over HTTPS to ``PaymentCallbackApi``, so the signature check and the
callback path are the real ones.
"""

import os
import urllib.request

from logger import get_logger

from gateway.mock import config, scenarios, state, wire
from integration.errors import PaymentError, ProviderNotConfigured
from integration.secrets import MOCK_PROVIDER, get_secret

logger = get_logger(__name__)

CALLBACK_PATH = f"/v1/payments/callbacks/{MOCK_PROVIDER}"
# Two callbacks must fit into the function's 30 seconds.
TIMEOUT_SECONDS = 10


def _gateway_error(message: str) -> PaymentError:
    return PaymentError("PAYMENT_GATEWAY_ERROR", message, status_code=502)


def _post(url: str, secret: str, body: bytes) -> None:
    request = urllib.request.Request(
        url, data=body, headers=wire.signed_headers(secret, body), method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS):
            pass
    except OSError as error:  # HTTP errors, connection failures and timeouts
        logger.error("Mock callback was not delivered: %s", error)
        raise _gateway_error(
            "The mock callback could not be delivered; simulate the outcome again"
        ) from error


def simulate(provider_order_ref: str, outcome: str) -> None:
    """Apply an outcome to a payment and deliver its callbacks.

    Nothing changes when a callback is needed but could not be sent for lack of the
    callback URL or the signing secret.
    """
    key = state.PAYMENT_PREFIX + provider_order_ref
    record = state.load(key)
    if not record:
        raise _gateway_error("Unknown mock gateway reference")

    record, callbacks = scenarios.apply(
        scenarios.Outcome(outcome),
        record,
        state.now_utc(),
        config.mock_settings()["refundDelaySeconds"],
    )
    base_url = os.environ.get("PAYMENT_CALLBACK_BASE_URL", "")
    secret = get_secret(MOCK_PROVIDER, "callback-secret") if callbacks else None
    if callbacks and not (base_url.startswith("https://") and secret):
        raise ProviderNotConfigured()

    due = record.get("succeedsAt")
    state.save(key, record, succeeds_at=state.from_iso(due) if due else None)
    for event in callbacks:
        _post(base_url.rstrip("/") + CALLBACK_PATH, secret, wire.encode(event))
