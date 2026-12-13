"""Errors of the payment feature, mapped to API responses by ``foundation.api``.

They live here because Payment Integration raises them too and must not import Foundation.
"""

from typing import Any, Dict, Optional


class PaymentError(Exception):
    """A rule violation with its API error code and HTTP status."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 409,
        details: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


class UnknownProvider(PaymentError):
    """No adapter is available for the named provider."""

    def __init__(self):
        super().__init__(
            "PAYMENT_PROVIDER_UNKNOWN", "Unknown payment provider", status_code=404
        )


class ProviderNotConfigured(PaymentError):
    """The mode has no usable adapter, or its credentials are missing."""

    def __init__(self):
        super().__init__(
            "PAYMENT_PROVIDER_NOT_CONFIGURED",
            "The payment provider is not configured",
            status_code=503,
        )


class InvalidSignature(PaymentError):
    """A callback failed its signature or timestamp check."""

    def __init__(self):
        super().__init__(
            "PAYMENT_SIGNATURE_INVALID", "Invalid callback signature", status_code=401
        )
