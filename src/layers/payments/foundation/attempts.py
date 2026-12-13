"""Online attempts of an order: start one, or settle the one in progress.

An order has at most one attempt in progress. Every status change is conditional on the
status that was read, so concurrent requests cannot start a second one.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from logger import get_logger
from models import utc_now_iso

from foundation import lookup, settings, store, timeline
from foundation.errors import PaymentError
from foundation.ids import new_id
from foundation.models import (
    AttemptChannel,
    AttemptStatus,
    OrderStatus,
    PaymentAttempt,
)
from integration.errors import ProviderNotConfigured
from integration.models import FailureCode, GatewayPaymentStatus
from integration.port import GatewayPort
from integration.registry import adapter_for, adapter_for_mode, provider_for_mode

logger = get_logger(__name__)

_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# Longer than the function timeout: an attempt still without a session was abandoned.
SESSION_GRACE_SECONDS = 60

Record = Dict[str, Any]


@dataclass(frozen=True)
class Gateway:
    """The adapter new attempts use now."""

    adapter: GatewayPort
    provider: str
    mode: str


def current_gateway() -> Gateway:
    """``503 PAYMENT_PROVIDER_NOT_CONFIGURED`` when the mode has no usable adapter."""
    mode = settings.get_settings()["mode"]
    merchant_provider = settings.get_merchant().get("provider")
    return Gateway(
        adapter=adapter_for_mode(mode, merchant_provider),
        provider=provider_for_mode(mode, merchant_provider),
        mode=mode,
    )


def _gateway_error() -> PaymentError:
    return PaymentError(
        "PAYMENT_GATEWAY_ERROR", "The payment provider could not be reached", 502
    )


def _attempt_update(
    tour_id: str, attempt: Record, expected: str, changes: Record
) -> store.Operation:
    changes = {**changes, "updatedAt": utc_now_iso()}
    names = {f"#{name}": name for name in changes}
    names["#attemptStatus"] = "attemptStatus"
    return {
        "Update": {
            "TableName": store.payment_table(tour_id),
            "Key": {"orderId": attempt["orderId"], "sk": attempt["sk"]},
            "UpdateExpression": "SET "
            + ", ".join(f"#{name} = :{name}" for name in changes),
            "ConditionExpression": "#attemptStatus = :expected",
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": {
                **{f":{name}": value for name, value in changes.items()},
                ":expected": expected,
            },
        }
    }


def _order_move(
    tour_id: str, order_id: str, expected: OrderStatus, target: OrderStatus
) -> store.Operation:
    return {
        "Update": {
            "TableName": store.payment_table(tour_id),
            "Key": {"orderId": order_id, "sk": "ORDER"},
            "UpdateExpression": "SET #status = :target, updatedAt = :now",
            "ConditionExpression": "#status = :expected",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":target": target.value,
                ":expected": expected.value,
                ":now": utc_now_iso(),
            },
        }
    }


def _release(
    order: Record,
    attempt: Record,
    status: AttemptStatus,
    actor: str,
    failure_code: Optional[str] = None,
    watched: bool = False,
) -> None:
    """End the attempt in progress and reopen the order.

    ``watched`` leaves the poller's work item, because the provider has not given a
    final answer; an ``UNKNOWN`` attempt then stays ``UNKNOWN``. With a final answer it
    can only become ``FAILED``.
    """
    tour_id, order_id = order["tourId"], order["orderId"]
    current = attempt["attemptStatus"]
    operations = [
        _order_move(tour_id, order_id, OrderStatus.IN_PROGRESS, OrderStatus.OPEN)
    ]
    event_type = timeline.ATTEMPT_RELEASED
    unknown = current == AttemptStatus.UNKNOWN.value
    if unknown and not watched:
        status = AttemptStatus.FAILED
    if not (unknown and watched):
        changes = {"attemptStatus": status.value}
        if failure_code:
            changes["failureCode"] = failure_code
        operations.append(_attempt_update(tour_id, attempt, current, changes))
        event_type = (
            timeline.ATTEMPT_EXPIRED
            if status == AttemptStatus.EXPIRED
            else timeline.ATTEMPT_FAILED
        )
    details = {"attemptId": attempt["attemptId"]}
    if failure_code:
        details["failureCode"] = failure_code
    operations.append(
        timeline.event_op(
            tour_id,
            order_id,
            event_type,
            actor,
            OrderStatus.IN_PROGRESS.value,
            OrderStatus.OPEN.value,
            details,
        )
    )
    if not watched:
        operations.append(lookup.unwatch_attempt_op(attempt["attemptId"]))
    store.commit(operations)


def settle_active(order: Record, attempt: Record) -> bool:
    """Check the attempt in progress of an ``IN_PROGRESS`` order.

    ``True``: it is still pending and unexpired, so it is handed out again. ``False``:
    it has ended (or given up) and the order is ``OPEN`` for a new one. The provider is
    asked first, so a payment that went through is never paid a second time.
    """
    status = attempt["attemptStatus"]
    now = datetime.now(timezone.utc)

    if status == AttemptStatus.INITIATED.value:
        started = datetime.strptime(attempt["createdAt"], _TIME_FORMAT).replace(
            tzinfo=timezone.utc
        )
        if now - started < timedelta(seconds=SESSION_GRACE_SECONDS):
            raise store.state_changed()  # another request is creating the session
        _release(
            order,
            attempt,
            AttemptStatus.FAILED,
            timeline.SYSTEM,
            FailureCode.GATEWAY_ERROR.value,
        )
        return False

    try:
        result = adapter_for(attempt["provider"]).query_payment(
            attempt["providerOrderRef"]
        )
    except PaymentError:
        raise
    except Exception as error:  # any provider failure; nothing is known, so stop
        logger.error(
            "Payment status query failed: orderId=%s attemptId=%s error=%s",
            order["orderId"],
            attempt["attemptId"],
            type(error).__name__,
        )
        raise _gateway_error() from error

    if result.status == GatewayPaymentStatus.SUCCESS:
        # Applied by the callback or the status poller, never by paying again.
        raise PaymentError(
            "PAYMENT_STATE_CHANGED",
            "The payment went through and is being confirmed; reload shortly",
        )
    if result.status in (GatewayPaymentStatus.FAILED, GatewayPaymentStatus.EXPIRED):
        _release(
            order,
            attempt,
            AttemptStatus(result.status.value),
            timeline.GATEWAY,
            result.failureCode.value if result.failureCode else None,
        )
        return False

    if (
        status == AttemptStatus.PENDING.value
        and now.strftime(_TIME_FORMAT) < attempt["expiresAt"]
    ):
        return True
    _release(
        order,
        attempt,
        AttemptStatus.EXPIRED,
        timeline.SYSTEM,
        FailureCode.TIMEOUT.value,
        watched=True,
    )
    return False


def _expiry(order: Record, ttl_minutes: int) -> str:
    """End of a session starting now, never after a request's own expiry."""
    expires = (datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)).strftime(
        _TIME_FORMAT
    )
    return min(expires, order.get("expiresAt") or expires)


def start(order: Record, actor: str, gateway: Optional[Gateway] = None) -> Record:
    """Start an attempt on an ``OPEN`` order and return it, ``PENDING`` with a session.

    A provider failure leaves the attempt ``FAILED`` and the order ``OPEN``.
    """
    gateway = gateway or current_gateway()
    config = settings.get_settings()
    tour_id, order_id = order["tourId"], order["orderId"]
    attempt = PaymentAttempt(
        attemptId=new_id("att"),
        orderId=order_id,
        channel=AttemptChannel.UPI_INTENT,
        amountPaise=int(order["amountPaise"]),
        provider=gateway.provider,
        mode=gateway.mode,
        expiresAt=_expiry(order, config["sessionTtlMinutes"]),
        createdBy=actor,
    ).to_item()
    store.commit(
        [
            _order_move(tour_id, order_id, OrderStatus.OPEN, OrderStatus.IN_PROGRESS),
            {"Put": {"TableName": store.payment_table(tour_id), "Item": attempt}},
            timeline.event_op(
                tour_id,
                order_id,
                timeline.ATTEMPT_CREATED,
                actor,
                OrderStatus.OPEN.value,
                OrderStatus.IN_PROGRESS.value,
                {"attemptId": attempt["attemptId"]},
            ),
        ]
    )

    try:
        session = gateway.adapter.create_session(
            order, attempt, settings.get_merchant()
        )
    except Exception as error:  # any provider failure must release the order
        logger.error(
            "Payment session failed: orderId=%s attemptId=%s error=%s",
            order_id,
            attempt["attemptId"],
            type(error).__name__,
        )
        _release(
            order,
            attempt,
            AttemptStatus.FAILED,
            timeline.SYSTEM,
            FailureCode.GATEWAY_ERROR.value,
        )
        if isinstance(error, ProviderNotConfigured):
            raise
        raise _gateway_error() from error

    changes = {
        "attemptStatus": AttemptStatus.PENDING.value,
        "providerOrderRef": session.providerOrderRef,
        "expiresAt": session.expiresAt,
        "sessionPayload": session.payload,
    }
    store.commit(
        [
            _attempt_update(tour_id, attempt, AttemptStatus.INITIATED.value, changes),
            lookup.provider_order_op(
                gateway.provider,
                session.providerOrderRef,
                tour_id,
                order_id,
                attempt["attemptId"],
            ),
            lookup.watch_attempt_op(
                tour_id,
                order_id,
                attempt["attemptId"],
                config["pollBackoffMinutes"][0],
            ),
            timeline.event_op(
                tour_id,
                order_id,
                timeline.ATTEMPT_PENDING,
                actor,
                details={"attemptId": attempt["attemptId"]},
            ),
        ]
    )
    return {**attempt, **changes}
