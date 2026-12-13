"""Gateway callbacks: find the provider, verify the signature, return normalised events.

Nothing here changes payment data; the callback handler passes the events to Foundation.
"""

import hashlib
import hmac
import re
import time
from typing import List, Mapping, Optional, Sequence

from integration.errors import InvalidSignature, ProviderNotConfigured
from integration.models import GatewayEvent
from integration.registry import adapter_for

SIGNATURE_WINDOW_SECONDS = 300
_EPOCH_SECONDS = re.compile(r"[0-9]{1,12}")


def verify_signature(
    secrets: Sequence[str],
    timestamp: Optional[str],
    signature: Optional[str],
    raw_body: bytes,
) -> None:
    """Check a hex HMAC-SHA256 of ``<timestamp>.<raw body>`` made within 5 minutes.

    ``secrets`` holds the current and, during a rotation, the previous signing secret.
    """
    if not secrets:
        raise ProviderNotConfigured()
    if not (
        signature
        and timestamp
        and _EPOCH_SECONDS.fullmatch(timestamp)
        and abs(time.time() - int(timestamp)) <= SIGNATURE_WINDOW_SECONDS
    ):
        raise InvalidSignature()
    signed = timestamp.encode() + b"." + raw_body
    given = signature.encode()
    matches = [
        hmac.compare_digest(
            hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest().encode(),
            given,
        )
        for secret in secrets
    ]
    if not any(matches):
        raise InvalidSignature()


def verify_and_parse(
    provider: str, headers: Optional[Mapping[str, str]], raw_body: bytes
) -> List[GatewayEvent]:
    """Events of a verified callback."""
    adapter = adapter_for(provider)
    lowered = {name.lower(): value for name, value in (headers or {}).items()}
    return adapter.verify_and_parse_callback(lowered, raw_body)
