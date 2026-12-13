"""Shared plumbing of the payment API handlers."""

import functools
import json
import re
from typing import Any, Dict

from handler_utils import api_handler
from response import error_response
from validation import ValidationError, validate_tour_id

from foundation.errors import PaymentError

_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
DEFAULT_LIMIT = 50
MAX_LIMIT = 100


def payment_api_handler(error_message: str):
    """``api_handler`` that also maps validation and payment rule errors."""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(event, context):
            try:
                return func(event, context)
            except ValidationError as error:
                return error_response("VALIDATION_ERROR", str(error), 400)
            except PaymentError as error:
                return error_response(
                    error.code, error.message, error.status_code, error.details
                )

        return api_handler(error_message)(wrapper)

    return decorator


def json_body(event: Dict[str, Any]) -> Dict[str, Any]:
    """The request body as a JSON object."""
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError as error:
        raise ValidationError("Invalid JSON in request body") from error
    if not isinstance(body, dict):
        raise ValidationError("Request body must be a JSON object")
    return body


def tour_id_of(event: Dict[str, Any]) -> str:
    """The validated ``tourId`` of the path."""
    tour_id = (event.get("pathParameters") or {}).get("tourId") or ""
    validate_tour_id(tour_id)
    return tour_id


def validate_id(value: str, name: str) -> str:
    """The value, if it has the shape of a payment ID."""
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValidationError(f"{name} is not a valid ID")
    return value


def validate_order_id(order_id: str) -> str:
    """The ``orderId``, if it has the shape of one."""
    return validate_id(order_id, "orderId")


def path_id_of(event: Dict[str, Any], name: str) -> str:
    """A validated ID of the path, such as ``refundId``."""
    return validate_id((event.get("pathParameters") or {}).get(name) or "", name)


def order_id_of(event: Dict[str, Any]) -> str:
    """The validated ``orderId`` of the path."""
    return path_id_of(event, "orderId")


def limit_of(query: Dict[str, str]) -> int:
    """The page size of the ``limit`` query parameter."""
    raw = query.get("limit")
    if raw is None:
        return DEFAULT_LIMIT
    if not (raw.isdigit() and 1 <= int(raw) <= MAX_LIMIT):
        raise ValidationError(f"limit must be a number from 1 to {MAX_LIMIT}")
    return int(raw)


def caller_id(event: Dict[str, Any]) -> str:
    """Cognito ``sub`` of the caller."""
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    return claims.get("sub") or "UNKNOWN"
