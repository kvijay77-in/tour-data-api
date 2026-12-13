"""Apply the verified events of a gateway callback, each change once."""

from typing import List

from foundation import event_bridge, lookup
from integration.models import (
    GatewayEvent,
    GatewayPaymentEvent,
    GatewayRefundEvent,
    GatewayReversalEvent,
)


def apply_payment_event(
    provider: str, event: GatewayPaymentEvent
) -> event_bridge.Outcome:
    """Apply a payment result."""
    return event_bridge.apply_payment_event(provider, event)


def apply_refund_event(
    provider: str, event: GatewayRefundEvent
) -> event_bridge.Outcome:
    """Not supported yet. Failing keeps the callback for the provider to repeat."""
    raise NotImplementedError(
        f"Refund callbacks are not applied yet: {provider} {event.providerEventId}"
    )


def apply_reversal_event(
    provider: str, event: GatewayReversalEvent
) -> event_bridge.Outcome:
    """Not supported yet. Failing keeps the callback for the provider to repeat."""
    raise NotImplementedError(
        f"Reversal callbacks are not applied yet: {provider} {event.providerEventId}"
    )


def handle(provider: str, events: List[GatewayEvent]) -> None:
    """Apply each event once. The replay guard is written after the change.

    Applying is itself safe to repeat, so a delivery that stopped half way, or two at
    the same time, do no harm.
    """
    for event in events:
        if lookup.callback_seen(provider, event.providerEventId):
            continue
        if isinstance(event, GatewayPaymentEvent):
            outcome = apply_payment_event(provider, event)
        elif isinstance(event, GatewayRefundEvent):
            outcome = apply_refund_event(provider, event)
        else:
            outcome = apply_reversal_event(provider, event)
        if outcome != event_bridge.Outcome.REFUSED:
            lookup.record_callback(provider, event.providerEventId)
