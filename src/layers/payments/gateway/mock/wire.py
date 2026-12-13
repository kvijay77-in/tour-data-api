"""The mock's callback format and its signature headers.

The body is ``{"events": [{"kind": ..., <event fields>}]}``; the signature is the hex
HMAC-SHA256 of ``<timestamp>.<raw body>`` that ``integration.callbacks`` verifies.
"""

import hashlib
import hmac
import json
import time
from dataclasses import asdict
from typing import Dict, List

from integration.models import (
    GatewayEvent,
    GatewayPaymentEvent,
    GatewayRefundEvent,
    GatewayReversalEvent,
)

TIMESTAMP_HEADER = "X-Mock-Timestamp"
SIGNATURE_HEADER = "X-Mock-Signature"
_KINDS = {
    "PAYMENT": GatewayPaymentEvent,
    "REFUND": GatewayRefundEvent,
    "REVERSAL": GatewayReversalEvent,
}


def encode(event: GatewayEvent) -> bytes:
    """Callback body carrying one event."""
    kind = next(name for name, cls in _KINDS.items() if isinstance(event, cls))
    return json.dumps({"events": [{"kind": kind, **asdict(event)}]}).encode()


def decode(raw_body: bytes) -> List[GatewayEvent]:
    """Events of a verified callback body."""
    events = []
    for fields in json.loads(raw_body)["events"]:
        cls = _KINDS[fields.pop("kind")]
        events.append(cls(**fields))
    return events


def signed_headers(secret: str, raw_body: bytes) -> Dict[str, str]:
    """Headers of a callback signed now."""
    timestamp = str(int(time.time()))
    signature = hmac.new(
        secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256
    ).hexdigest()
    return {
        "Content-Type": "application/json",
        TIMESTAMP_HEADER: timestamp,
        SIGNATURE_HEADER: signature,
    }
