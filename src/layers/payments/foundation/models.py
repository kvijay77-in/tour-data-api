"""Records of the ``Payment-{tourId}`` table and their status values.

Every item is ``orderId`` + ``sk``. The table's indexes are sparse: only ``ORDER`` items
use ``participantId``, ``createdAt``, ``status``, ``updatedAt`` and ``activityKey`` as index
keys, so the other records store their status under their own attribute name.

Amounts are integers in paise; times are ISO 8601 UTC.
"""

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from models import utc_now_iso

from integration.models import ReversalStatus, ReversalType


class OrderPurpose(str, Enum):
    """What an order pays for."""

    ACTIVITY = "ACTIVITY"
    REQUEST = "REQUEST"


class OrderStatus(str, Enum):
    """Order lifecycle."""

    OPEN = "OPEN"
    IN_PROGRESS = "IN_PROGRESS"
    PAID = "PAID"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    REVERSED = "REVERSED"


class OrderFlag(str, Enum):
    """Conditions of an order that an organizer should know about."""

    LATE_COMPLETION = "LATE_COMPLETION"
    DUPLICATE = "DUPLICATE"
    OVERPAID = "OVERPAID"


class AttemptChannel(str, Enum):
    """How an attempt pays."""

    UPI_INTENT = "UPI_INTENT"
    OFFLINE = "OFFLINE"


class AttemptStatus(str, Enum):
    """Attempt lifecycle."""

    INITIATED = "INITIATED"
    PENDING = "PENDING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"
    REVERSED = "REVERSED"


class OfflineMethod(str, Enum):
    """How an offline payment was received."""

    CASH = "CASH"
    BANK_TRANSFER = "BANK_TRANSFER"


class RefundStatus(str, Enum):
    """Refund lifecycle."""

    REQUESTED = "REQUESTED"
    PENDING = "PENDING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class RefundMode(str, Enum):
    """Where the refund money moves."""

    GATEWAY = "GATEWAY"
    OUTSIDE_GATEWAY = "OUTSIDE_GATEWAY"


def _item(record: Any, sk: str) -> Dict[str, Any]:
    data = {
        key: value.value if isinstance(value, Enum) else value
        for key, value in asdict(record).items()
        if value is not None
    }
    data["sk"] = sk
    return data


def _with_own_status(data: Dict[str, Any], attribute: str) -> Dict[str, Any]:
    data[attribute] = data.pop("status")
    return data


@dataclass
class PaymentOrder:
    """What one participant owes for one activity occurrence or one request."""

    orderId: str
    tourId: str
    purpose: OrderPurpose
    participantType: str
    participantId: str
    profileId: str
    title: str
    amountPaise: int
    status: OrderStatus = OrderStatus.OPEN
    currency: str = "INR"
    eventId: Optional[str] = None
    occurrenceId: Optional[str] = None
    activityId: Optional[str] = None
    notes: Optional[str] = None
    paidPaise: int = 0
    refundedPaise: int = 0
    flags: List[str] = field(default_factory=list)
    expiresAt: Optional[str] = None
    paidAt: Optional[str] = None
    createdBy: Optional[str] = None
    createdAt: str = field(default_factory=utc_now_iso)
    updatedAt: str = field(default_factory=utc_now_iso)

    def to_item(self) -> Dict[str, Any]:
        data = _item(self, "ORDER")
        if self.occurrenceId and self.activityId:
            data["activityKey"] = f"{self.occurrenceId}#{self.activityId}"
        return data


@dataclass
class PaymentAttempt:
    """One try at paying an order, online or offline."""

    attemptId: str
    orderId: str
    channel: AttemptChannel
    amountPaise: int
    status: AttemptStatus = AttemptStatus.INITIATED
    provider: Optional[str] = None
    mode: Optional[str] = None
    providerOrderRef: Optional[str] = None
    providerTxnRef: Optional[str] = None
    utr: Optional[str] = None
    maskedVpa: Optional[str] = None
    failureCode: Optional[str] = None
    offlineMethod: Optional[OfflineMethod] = None
    offlineReference: Optional[str] = None
    paidOn: Optional[str] = None
    expiresAt: Optional[str] = None
    # Provider-specific launch data, returned again while the attempt is pending.
    sessionPayload: Optional[Dict[str, Any]] = None
    createdBy: Optional[str] = None
    createdAt: str = field(default_factory=utc_now_iso)
    updatedAt: str = field(default_factory=utc_now_iso)

    def to_item(self) -> Dict[str, Any]:
        return _with_own_status(
            _item(self, f"ATTEMPT#{self.attemptId}"), "attemptStatus"
        )


@dataclass
class PaymentRefund:
    """Money returned from one successful attempt."""

    refundId: str
    orderId: str
    attemptId: str
    amountPaise: int
    mode: RefundMode
    reason: str
    requestedBy: str
    status: RefundStatus = RefundStatus.REQUESTED
    reference: Optional[str] = None
    providerRefundRef: Optional[str] = None
    failureCode: Optional[str] = None
    # Times the provider was asked; a retry is one more.
    sends: int = 0
    createdAt: str = field(default_factory=utc_now_iso)
    updatedAt: str = field(default_factory=utc_now_iso)

    def to_item(self) -> Dict[str, Any]:
        return _with_own_status(_item(self, f"REFUND#{self.refundId}"), "refundStatus")


@dataclass
class PaymentReversal:
    """A bank reversal or a dispute reported by the gateway."""

    reversalId: str
    orderId: str
    attemptId: str
    type: ReversalType
    amountPaise: int
    occurredAt: str
    status: ReversalStatus = ReversalStatus.OPEN
    createdAt: str = field(default_factory=utc_now_iso)
    updatedAt: str = field(default_factory=utc_now_iso)

    def to_item(self) -> Dict[str, Any]:
        return _with_own_status(
            _item(self, f"REVERSAL#{self.reversalId}"), "reversalStatus"
        )


@dataclass
class PaymentEvent:
    """One entry of an order's append-only timeline."""

    orderId: str
    type: str
    actor: str
    seq: int = 0
    fromStatus: Optional[str] = None
    toStatus: Optional[str] = None
    details: Optional[Dict[str, Any]] = None
    at: str = field(default_factory=utc_now_iso)

    def to_item(self) -> Dict[str, Any]:
        data = _item(self, f"EVT#{self.at}#{self.seq:04d}")
        for attribute, name in (("fromStatus", "from"), ("toStatus", "to")):
            if attribute in data:
                data[name] = data.pop(attribute)
        return data
