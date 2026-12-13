"""POST /v1/payments/mock/simulate (dev and test): drive a mock gateway outcome.

``rider_handler`` serves PaymentsRiderApi (the caller's own orders only) and
``mgmt_handler`` serves PaymentsMgmtApi. Neither is deployed where ``MOCK`` is not allowed.
"""

import re
import sys
from typing import Any, Dict

from rbac import Permission, require_permission
from response import success_response
from rider_identity import resolve_caller_profile_id
from validation import ValidationError, validate_tour_id

from foundation import records
from foundation.api import json_body, payment_api_handler
from foundation.errors import PaymentError
from gateway.mock.scenarios import Outcome
from gateway.mock.simulate import simulate
from integration.registry import adapter_for
from integration.secrets import MOCK_PROVIDER

sys.path.insert(0, "/opt/python")

FIELDS = {"tourId", "orderId", "attemptId", "outcome"}
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _request(event: Dict[str, Any]) -> Dict[str, str]:
    body = json_body(event)
    if set(body) != FIELDS or not all(
        isinstance(value, str) for value in body.values()
    ):
        raise ValidationError(
            "The body must be { tourId, orderId, attemptId, outcome } with text values"
        )
    validate_tour_id(body["tourId"])
    for field in ("orderId", "attemptId"):
        if not _ID.fullmatch(body[field]):
            raise ValidationError(f"{field} is not a valid ID")
    if body["outcome"] not in {outcome.value for outcome in Outcome}:
        raise ValidationError(
            f"outcome must be one of: {', '.join(o.value for o in Outcome)}"
        )
    return body


def _order_not_found() -> PaymentError:
    return PaymentError("PAYMENT_ORDER_NOT_FOUND", "Payment order not found", 404)


def _drive(body: Dict[str, str]) -> Dict[str, Any]:
    adapter_for(MOCK_PROVIDER)  # 404 where the mock is not allowed
    attempt = records.find_attempt(body["tourId"], body["orderId"], body["attemptId"])
    if (
        not attempt
        or attempt.get("provider") != MOCK_PROVIDER
        or not attempt.get("providerOrderRef")
    ):
        raise ValidationError("attemptId is not a mock attempt of this order")
    simulate(attempt["providerOrderRef"], body["outcome"])
    return success_response(
        {"attemptId": body["attemptId"], "outcome": body["outcome"]}, 202
    )


@payment_api_handler("Failed to simulate the payment")
def rider_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_SELF)
    if deny:
        return deny
    body = _request(event)
    profile_id = resolve_caller_profile_id(event)
    order = records.find_order(body["tourId"], body["orderId"])
    # Another rider's order looks the same as an unknown one.
    if not order or not profile_id or order.get("profileId") != profile_id:
        raise _order_not_found()
    return _drive(body)


@payment_api_handler("Failed to simulate the payment")
def mgmt_handler(event, context):
    deny = require_permission(event, Permission.PAYMENT_MANAGE)
    if deny:
        return deny
    body = _request(event)
    if not records.find_order(body["tourId"], body["orderId"]):
        raise _order_not_found()
    return _drive(body)
