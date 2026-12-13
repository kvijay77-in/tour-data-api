"""Business errors of the payment feature, mapped to API responses by ``foundation.api``."""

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
