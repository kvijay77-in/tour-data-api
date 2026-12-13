"""Provider-independent results returned by gateway adapters.

Adapters translate their provider's answers into these records, so Foundation never sees a
provider's own field names or codes. Amounts are integers in paise; times are ISO 8601 UTC.
"""

from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Any, Dict, Optional, Tuple, Union


class FailureCode(str, Enum):
    """Why a payment or refund failed."""

    USER_CANCELLED = "USER_CANCELLED"
    DECLINED = "DECLINED"
    INSUFFICIENT_FUNDS = "INSUFFICIENT_FUNDS"
    TIMEOUT = "TIMEOUT"
    RISK_REJECTED = "RISK_REJECTED"
    GATEWAY_ERROR = "GATEWAY_ERROR"
    UNKNOWN = "UNKNOWN"


class GatewayPaymentStatus(str, Enum):
    """State of a payment at the provider."""

    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    PENDING = "PENDING"
    EXPIRED = "EXPIRED"


class GatewayRefundStatus(str, Enum):
    """State of a refund at the provider."""

    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    PENDING = "PENDING"


class ReversalType(str, Enum):
    """Money taken back without a refund."""

    REVERSAL = "REVERSAL"
    DISPUTE = "DISPUTE"


class ReversalStatus(str, Enum):
    """Reversal or dispute outcome."""

    OPEN = "OPEN"
    WON = "WON"
    LOST = "LOST"
    REVERSED = "REVERSED"


class SettlementLineType(str, Enum):
    """What a settlement line settles."""

    PAYMENT = "PAYMENT"
    REFUND = "REFUND"


def _coerce(record: Any, field: str, enum: type) -> None:
    """Store the enum member of a field; an unknown value raises ``ValueError``."""
    object.__setattr__(record, field, enum(getattr(record, field)))


def _failure_code(record: Any) -> None:
    """A code outside the list becomes ``UNKNOWN``."""
    if record.failureCode is None:
        return
    try:
        _coerce(record, "failureCode", FailureCode)
    except ValueError:
        object.__setattr__(record, "failureCode", FailureCode.UNKNOWN)


def _paise(record: Any, *fields: str, signed: bool = False) -> None:
    for field in fields:
        value = getattr(record, field)
        is_integer = isinstance(value, int) and not isinstance(value, bool)
        if not is_integer or (value < 0 and not signed):
            raise ValueError(f"{field} must be an integer amount in paise")


@dataclass(frozen=True)
class GatewaySession:
    """What the app needs to launch a payment. ``payload`` is provider-specific."""

    provider: str
    mode: str
    providerOrderRef: str
    payload: Dict[str, Any]
    expiresAt: str


@dataclass(frozen=True)
class GatewayPaymentEvent:
    """State of a payment, from a callback or a status query.

    ``providerEventId`` is unique per change: callback replays are detected by it.
    """

    providerEventId: str
    providerOrderRef: str
    status: GatewayPaymentStatus
    amountPaise: int
    occurredAt: str
    providerTxnRef: Optional[str] = None
    utr: Optional[str] = None
    maskedVpa: Optional[str] = None
    failureCode: Optional[FailureCode] = None

    def __post_init__(self):
        _coerce(self, "status", GatewayPaymentStatus)
        _failure_code(self)
        _paise(self, "amountPaise")


@dataclass(frozen=True)
class GatewayRefundEvent:
    """State of a refund, from a callback, a status query or the refund request."""

    providerEventId: str
    providerRefundRef: str
    providerOrderRef: str
    status: GatewayRefundStatus
    amountPaise: int
    occurredAt: str
    failureCode: Optional[FailureCode] = None

    def __post_init__(self):
        _coerce(self, "status", GatewayRefundStatus)
        _failure_code(self)
        _paise(self, "amountPaise")


@dataclass(frozen=True)
class GatewayReversalEvent:
    """A bank reversal or a dispute. ``providerReversalRef`` links its later changes."""

    providerEventId: str
    providerReversalRef: str
    providerOrderRef: str
    type: ReversalType
    status: ReversalStatus
    amountPaise: int
    occurredAt: str
    providerTxnRef: Optional[str] = None

    def __post_init__(self):
        _coerce(self, "type", ReversalType)
        _coerce(self, "status", ReversalStatus)
        _paise(self, "amountPaise")


GatewayEvent = Union[GatewayPaymentEvent, GatewayRefundEvent, GatewayReversalEvent]


@dataclass(frozen=True)
class GatewaySettlementLine:
    """One payment or refund inside a settlement.

    ``providerRef`` is the transaction or refund reference. Refund lines may be negative.
    """

    type: SettlementLineType
    providerRef: str
    grossPaise: int
    feePaise: int
    taxPaise: int
    netPaise: int

    def __post_init__(self):
        _coerce(self, "type", SettlementLineType)
        _paise(self, "grossPaise", "feePaise", "taxPaise", "netPaise", signed=True)


@dataclass(frozen=True)
class GatewaySettlement:
    """One transfer of the provider to the merchant's bank account."""

    provider: str
    providerSettlementRef: str
    settlementDate: date
    grossPaise: int
    feesPaise: int
    taxPaise: int
    netPaise: int
    lines: Tuple[GatewaySettlementLine, ...] = ()
    utr: Optional[str] = None

    def __post_init__(self):
        object.__setattr__(self, "lines", tuple(self.lines))
        _paise(self, "grossPaise", "feesPaise", "taxPaise", "netPaise", signed=True)
