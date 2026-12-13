"""The interface every gateway adapter implements.

``order``, ``attempt``, ``refund`` and ``merchant`` are the stored records (the ``Payment``
table items and the ``PAYMENT/MERCHANT`` values), so numbers read back from DynamoDB may be
``Decimal``. An adapter raises ``ProviderNotConfigured`` when its credentials are missing.
"""

from datetime import date
from typing import Any, List, Mapping, Protocol

from integration.models import (
    GatewayEvent,
    GatewayPaymentEvent,
    GatewayRefundEvent,
    GatewaySession,
    GatewaySettlement,
)

Record = Mapping[str, Any]


class GatewayPort(Protocol):
    """One provider's payments, refunds, settlements and callbacks."""

    def create_session(
        self, order: Record, attempt: Record, merchant: Record
    ) -> GatewaySession:
        """Start a payment at the provider."""

    def query_payment(self, provider_order_ref: str) -> GatewayPaymentEvent:
        """Current state of a payment."""

    def refund(self, attempt: Record, refund: Record) -> GatewayRefundEvent:
        """Ask the provider to return money of a successful attempt."""

    def query_refund(self, provider_refund_ref: str) -> GatewayRefundEvent:
        """Current state of a refund."""

    def fetch_settlements(self, settlement_date: date) -> List[GatewaySettlement]:
        """Settlements the provider made on the date."""

    def verify_and_parse_callback(
        self, headers: Mapping[str, str], raw_body: bytes
    ) -> List[GatewayEvent]:
        """Check the signature, then read the body. Header names are lower-case.

        Raises ``InvalidSignature`` before anything in the body is used.
        """

    def credential_names(self) -> List[str]:
        """SSM parameter names the provider needs."""
