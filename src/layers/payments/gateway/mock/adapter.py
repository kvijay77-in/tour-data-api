"""``GatewayPort`` of the mock provider.

Payments and refunds exist only as records in ``PaymentLookup``; the simulate endpoint
(``gateway.mock.simulate``) decides how a payment ends.
"""

import hashlib
import secrets
from datetime import date, timedelta
from typing import Any, List, Mapping, Tuple
from urllib.parse import urlencode

from gateway.mock import config, events, state, wire
from integration import callbacks
from integration.errors import PaymentError
from integration.models import (
    GatewayEvent,
    GatewayPaymentEvent,
    GatewayRefundEvent,
    GatewaySession,
    GatewaySettlement,
    GatewaySettlementLine,
    SettlementLineType,
)
from integration.registry import MOCK_MODE, MOCK_PAYEE_NAME
from integration.secrets import MOCK_CREDENTIALS, MOCK_PROVIDER, callback_secrets

Record = Mapping[str, Any]

MOCK_VPA = "mock@upi"
MASKED_PAYER_VPA = "mo****@mockupi"


def _suffix(identifier: str) -> str:
    return identifier.split("_", 1)[-1]


def _digits(seed: str) -> str:
    """12 digits, the shape of a UTR."""
    number = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:8], "big")
    return f"{number % 10**12:012d}"


def _basis_points(amount: int, bps: int) -> int:
    """``amount * bps / 10000``, rounded half up."""
    return (amount * bps + 5000) // 10000


def _required(key: str) -> Record:
    record = state.load(key)
    if not record:
        raise PaymentError(
            "PAYMENT_GATEWAY_ERROR", "Unknown mock gateway reference", status_code=502
        )
    return record


def _settlement_line(record: Record, fees: Mapping[str, int]) -> GatewaySettlementLine:
    amount = record["amountPaise"]
    if record["refKey"].startswith(state.REFUND_PREFIX):
        return GatewaySettlementLine(
            type=SettlementLineType.REFUND,
            providerRef=record["providerRefundRef"],
            grossPaise=-amount,
            feePaise=0,
            taxPaise=0,
            netPaise=-amount,
        )
    fee = _basis_points(amount, fees["feeBps"])
    tax = _basis_points(fee, fees["taxBps"])
    return GatewaySettlementLine(
        type=SettlementLineType.PAYMENT,
        providerRef=record["providerTxnRef"],
        grossPaise=amount,
        feePaise=fee,
        taxPaise=tax,
        netPaise=amount - fee - tax,
    )


class Adapter:
    """The mock payment provider."""

    def create_session(
        self, order: Record, attempt: Record, merchant: Record
    ) -> GatewaySession:
        """Store a ``PENDING`` payment and describe how to launch it."""
        suffix = _suffix(attempt["attemptId"])
        ref = f"mock_ord_{suffix}"
        amount = int(attempt["amountPaise"])
        payee = merchant.get("displayName") or MOCK_PAYEE_NAME
        now = state.now_utc()
        state.save(
            state.PAYMENT_PREFIX + ref,
            {
                "providerOrderRef": ref,
                "amountPaise": amount,
                "status": "PENDING",
                "occurredAt": state.iso(now),
                "providerTxnRef": f"mock_txn_{suffix}",
                "utr": _digits(ref),
                "maskedVpa": MASKED_PAYER_VPA,
            },
        )
        ttl = timedelta(minutes=config.mock_settings()["sessionTtlMinutes"])
        intent = urlencode(
            {
                "pa": merchant.get("payeeVpa") or MOCK_VPA,
                "am": f"{amount // 100}.{amount % 100:02d}",
                "cu": order.get("currency", "INR"),
            },
            safe="@",
        )
        return GatewaySession(
            provider=MOCK_PROVIDER,
            mode=MOCK_MODE,
            providerOrderRef=ref,
            payload={
                "mockSessionId": f"mock_ses_{suffix}",
                "providerOrderRef": ref,
                "amountPaise": amount,
                "payeeName": payee,
                "upiIntentUri": f"upi://pay?{intent}",
            },
            expiresAt=attempt.get("expiresAt") or state.iso(now + ttl),
        )

    def query_payment(self, provider_order_ref: str) -> GatewayPaymentEvent:
        """Current state of a payment."""
        record = _required(state.PAYMENT_PREFIX + provider_order_ref)
        return events.payment_event(record, state.now_utc())

    def refund(self, attempt: Record, refund: Record) -> GatewayRefundEvent:
        """Start a refund. Each call is a new provider refund, so a retry is one too."""
        order_ref = attempt["providerOrderRef"]
        payment = state.load(state.PAYMENT_PREFIX + order_ref) or {}
        fails = bool(payment.get("refundFails"))
        ref = f"mock_rfd_{_suffix(refund['refundId'])}_{secrets.token_hex(4)}"
        now = state.now_utc()
        delay = timedelta(seconds=config.mock_settings()["refundDelaySeconds"])
        record = {
            "providerRefundRef": ref,
            "providerOrderRef": order_ref,
            "amountPaise": int(refund["amountPaise"]),
            "fails": fails,
            "createdAt": state.iso(now),
            "resolvesAt": state.iso(now + delay),
        }
        state.save(
            state.REFUND_PREFIX + ref,
            record,
            succeeds_at=None if fails else now + delay,
        )
        return events.refund_event(record, now)

    def query_refund(self, provider_refund_ref: str) -> GatewayRefundEvent:
        """Current state of a refund."""
        record = _required(state.REFUND_PREFIX + provider_refund_ref)
        return events.refund_event(record, state.now_utc())

    def fetch_settlements(self, settlement_date: date) -> List[GatewaySettlement]:
        """One settlement of the previous day's successes and refunds (IST days)."""
        records = state.succeeded_on(settlement_date - timedelta(days=1))
        if not records:
            return []
        fees = config.mock_settings()
        lines: Tuple[GatewaySettlementLine, ...] = tuple(
            _settlement_line(record, fees)
            for record in sorted(records, key=lambda item: item["refKey"])
        )
        ref = f"mock_stl_{settlement_date:%Y%m%d}"
        return [
            GatewaySettlement(
                provider=MOCK_PROVIDER,
                providerSettlementRef=ref,
                settlementDate=settlement_date,
                grossPaise=sum(line.grossPaise for line in lines),
                feesPaise=sum(line.feePaise for line in lines),
                taxPaise=sum(line.taxPaise for line in lines),
                netPaise=sum(line.netPaise for line in lines),
                lines=lines,
                utr=_digits(ref),
            )
        ]

    def verify_and_parse_callback(
        self, headers: Mapping[str, str], raw_body: bytes
    ) -> List[GatewayEvent]:
        """Check the signature with the current or previous secret, then read the body."""
        callbacks.verify_signature(
            callback_secrets(MOCK_PROVIDER),
            headers.get(wire.TIMESTAMP_HEADER.lower()),
            headers.get(wire.SIGNATURE_HEADER.lower()),
            raw_body,
        )
        return wire.decode(raw_body)

    def credential_names(self) -> List[str]:
        """SSM parameter names of the mock."""
        return list(MOCK_CREDENTIALS)
