"""Shared plumbing of the payment API handlers."""

import functools
import json
from typing import Any, Dict

from handler_utils import api_handler
from response import error_response
from validation import ValidationError

from foundation.errors import PaymentError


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


def caller_id(event: Dict[str, Any]) -> str:
    """Cognito ``sub`` of the caller."""
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    return claims.get("sub") or "UNKNOWN"
