"""Refunds of a successful attempt, through the gateway or recorded outside it.

``refundedPaise`` changes only when a refund succeeds. A refund never changes the
activity record or the applicant status, and the payments switch does not apply.

A gateway refund is stored as ``REQUESTED``, with its poller item, before the provider
is asked, so its amount is taken even if the call never returns.
"""

from typing import Any, Dict, Optional, Tuple

from logger import get_logger
from models import utc_now_iso
from validation import ValidationError

from foundation import (
    audit,
    bank_targets,
    exceptions,
    lookup,
    metrics,
    notify,
    records,
    settings,
    store,
    timeline,
    views,
)
from foundation.api import validate_id
from foundation.errors import PaymentError
from foundation.event_bridge import Outcome
from foundation.ids import new_id
from foundation.models import (
    AttemptChannel,
    AttemptStatus,
    PaymentRefund,
    RefundMode,
    RefundStatus,
)
from integration.errors import ProviderNotConfigured, UnknownProvider
from integration.models import FailureCode, GatewayRefundEvent, GatewayRefundStatus
from integration.port import GatewayPort
from integration.registry import adapter_for

logger = get_logger(__name__)

MAX_REASON_LENGTH = 500
MAX_REFERENCE_LENGTH = 100
_REQUIRED = {"amountPaise", "reason", "mode"}
_OPTIONAL = {"reference", "attemptId"}
# Refunds that have taken, or may still take, money of their attempt.
_COMMITTED = {
    RefundStatus.REQUESTED.value,
    RefundStatus.PENDING.value,
    RefundStatus.SUCCESS.value,
}
_TRIES = 3

Record = Dict[str, Any]


def _text(value: Any, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise ValidationError(f"{field} must be 1-{maximum} characters")
    return value.strip()


def validate_request(body: Dict[str, Any]) -> Dict[str, Any]:
    """``{amountPaise, reason, mode, reference?, attemptId?}``."""
    if not _REQUIRED <= set(body) <= _REQUIRED | _OPTIONAL:
        raise ValidationError(
            "The body must be { amountPaise, reason, mode, reference?, attemptId? }"
        )
    amount = body["amountPaise"]
    if type(amount) is not int or amount < 1:  # pylint: disable=unidiomatic-typecheck
        raise ValidationError("amountPaise must be a positive number of paise")
    if body["mode"] not in [mode.value for mode in RefundMode]:
        raise ValidationError("mode must be GATEWAY or OUTSIDE_GATEWAY")
    request = {
        "amountPaise": amount,
        "reason": _text(body["reason"], "reason", MAX_REASON_LENGTH),
        "mode": body["mode"],
    }
    if body["mode"] == RefundMode.OUTSIDE_GATEWAY.value:
        request["reference"] = _text(
            body.get("reference"), "reference", MAX_REFERENCE_LENGTH
        )
    elif "reference" in body:
        raise ValidationError("reference is only for OUTSIDE_GATEWAY refunds")
    if "attemptId" in body:
        request["attemptId"] = validate_id(body["attemptId"], "attemptId")
    return request


def _order_records(tour_id: str, order_id: str) -> Dict[str, Any]:
    records.require_tour(tour_id)
    found = records.load_records(tour_id, order_id)
    if not found:
        raise PaymentError("PAYMENT_ORDER_NOT_FOUND", "Payment order not found", 404)
    return found


def _attempt_of(found: Dict[str, Any], attempt_id: Optional[str]) -> Optional[Record]:
    """The named attempt, or the one that paid the order."""
    if not attempt_id:
        return views.paying_attempt(found)
    attempt = next((a for a in found["attempts"] if a["attemptId"] == attempt_id), None)
    if not attempt:
        raise ValidationError("attemptId is not an attempt of this order")
    return attempt


def _require_refundable(
    found: Dict[str, Any], attempt: Optional[Record], amount: int
) -> None:
    """The amount is still with the merchant: paid, not reversed and not refunded."""
    available = 0
    if attempt and attempt["attemptStatus"] == AttemptStatus.SUCCESS.value:
        available = int(attempt["amountPaise"]) - sum(
            int(refund["amountPaise"])
            for refund in found["refunds"]
            if refund["attemptId"] == attempt["attemptId"]
            and refund["refundStatus"] in _COMMITTED
        )
    if amount > available:
        raise PaymentError(
            "REFUND_EXCEEDS_PAID",
            "The amount is more than is left of this payment",
            422,
        )


def _adapter(provider: str) -> GatewayPort:
    try:
        return adapter_for(provider)
    except UnknownProvider as error:
        raise ProviderNotConfigured() from error


def _order_op(order: Record, expression: str, values: Record) -> store.Operation:
    return {
        "Update": {
            "TableName": store.payment_table(order["tourId"]),
            "Key": {"orderId": order["orderId"], "sk": "ORDER"},
            "UpdateExpression": expression,
            "ExpressionAttributeValues": {**values, ":now": utc_now_iso()},
        }
    }


def _claim_op(order: Record, refunded: int = 0) -> store.Operation:
    """Counts the order's refunds, so two at once cannot take the same money.

    ``refunded`` is added to ``refundedPaise`` for a refund that already succeeded.
    """
    read = int(order.get("refundSeq") or 0)
    expression = "SET refundSeq = :next, updatedAt = :now"
    values: Record = {":next": read + 1}
    if refunded:
        expression += " ADD refundedPaise :amount"
        values[":amount"] = refunded
    operation = _order_op(order, expression, values)
    update = operation["Update"]
    if read:
        update["ConditionExpression"] = "refundSeq = :read"
        update["ExpressionAttributeValues"][":read"] = read
    else:
        update["ConditionExpression"] = "attribute_not_exists(refundSeq)"
    return operation


def _still_paid_op(tour_id: str, attempt: Record) -> store.Operation:
    """Fails the transaction when the attempt was reversed meanwhile."""
    return {
        "ConditionCheck": {
            "TableName": store.payment_table(tour_id),
            "Key": {"orderId": attempt["orderId"], "sk": attempt["sk"]},
            "ConditionExpression": "attemptStatus = :success",
            "ExpressionAttributeValues": {":success": AttemptStatus.SUCCESS.value},
        }
    }


def _details(refund: Record) -> Record:
    return {"refundId": refund["refundId"], "attemptId": refund["attemptId"]}


def _event_op(
    tour_id: str, refund: Record, event_type: str, actor: str
) -> store.Operation:
    return timeline.event_op(
        tour_id, refund["orderId"], event_type, actor, details=_details(refund)
    )


def _watch_op(tour_id: str, refund: Record) -> store.Operation:
    delay = settings.get_settings()["pollBackoffMinutes"][0]
    return lookup.watch_refund_op(tour_id, refund["orderId"], refund["refundId"], delay)


def _finish(
    tour_id: str,
    refund: Record,
    status: RefundStatus,
    actor: str,
    failure_code: Optional[str] = None,
) -> bool:
    """Store the final result of a gateway refund and tell who needs to know.

    ``False`` when the refund changed meanwhile: nothing is stored.
    """
    order_id = refund["orderId"]
    succeeded = status == RefundStatus.SUCCESS
    changes = {"refundStatus": status.value}
    if failure_code:
        changes["failureCode"] = failure_code
    operations = [
        records.refund_update_op(
            tour_id,
            refund,
            refund["refundStatus"],
            changes,
            remove=() if failure_code else ("failureCode",),
        ),
        lookup.unwatch_refund_op(refund["refundId"]),
        _event_op(
            tour_id,
            refund,
            timeline.REFUND_SUCCEEDED if succeeded else timeline.REFUND_FAILED,
            actor,
        ),
    ]
    if succeeded:
        operations.append(
            _order_op(
                {"tourId": tour_id, "orderId": order_id},
                "SET updatedAt = :now ADD refundedPaise :amount",
                {":amount": int(refund["amountPaise"])},
            )
        )
    else:
        details = _details(refund)
        if failure_code:
            details["failureCode"] = failure_code
        operations.append(
            exceptions.exception_op(
                exceptions.REFUND_FAILED,
                tour_id,
                order_id,
                # A retry that fails again is a new case.
                f"{refund['refundId']}#{int(refund.get('sends') or 0)}",
                details,
            )
        )
    if not store.try_commit(operations):
        return False

    order = records.find_order(tour_id, order_id)
    if succeeded:
        notify.refund_processed(order, refund)
    else:
        metrics.count(metrics.REFUND_FAILURE)
        notify.refund_failed(order, refund)
    return True


def abandon(tour_id: str, refund: Record) -> bool:
    """Fail a ``REQUESTED`` refund whose provider call never returned, so it can be
    retried. ``False`` when it changed meanwhile.
    """
    return _finish(
        tour_id,
        refund,
        RefundStatus.FAILED,
        timeline.SYSTEM,
        FailureCode.GATEWAY_ERROR.value,
    )


def _send(tour_id: str, adapter: GatewayPort, attempt: Record, refund: Record) -> None:
    """Ask the provider for a ``REQUESTED`` refund and store its answer.

    A call that fails leaves the refund ``FAILED``, to be retried by an administrator.
    """
    provider = attempt["provider"]
    try:
        result = adapter.refund(attempt, refund)
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.error(
            "Refund request failed: orderId=%s refundId=%s error=%s",
            refund["orderId"],
            refund["refundId"],
            type(error).__name__,
        )
        _finish(
            tour_id,
            refund,
            RefundStatus.FAILED,
            timeline.SYSTEM,
            FailureCode.GATEWAY_ERROR.value,
        )
        return

    store.commit(
        [
            records.refund_update_op(
                tour_id,
                refund,
                RefundStatus.REQUESTED.value,
                {
                    "refundStatus": RefundStatus.PENDING.value,
                    "providerRefundRef": result.providerRefundRef,
                },
            ),
            lookup.provider_refund_op(
                provider,
                result.providerRefundRef,
                tour_id,
                refund["orderId"],
                attempt["attemptId"],
                refund["refundId"],
            ),
            _event_op(tour_id, refund, timeline.REFUND_PENDING, timeline.SYSTEM),
        ]
    )
    if result.status != GatewayRefundStatus.PENDING:
        apply_refund_event(provider, result)


def _refund_of(found: Dict[str, Any], refund_id: str) -> Optional[Record]:
    return next((r for r in found["refunds"] if r["refundId"] == refund_id), None)


def create_refund(
    tour_id: str, order_id: str, actor: str, request: Record
) -> Tuple[int, Dict[str, Any]]:
    """Refund a validated request: ``201 {refund, order}``."""
    found = _order_records(tour_id, order_id)
    attempt = _attempt_of(found, request.get("attemptId"))
    outside = request["mode"] == RefundMode.OUTSIDE_GATEWAY.value
    if not outside and attempt and attempt["channel"] != AttemptChannel.UPI_INTENT:
        raise PaymentError(
            "REFUND_MODE_NOT_ALLOWED",
            "This payment can only be refunded outside the gateway",
            422,
        )
    amount = request["amountPaise"]
    _require_refundable(found, attempt, amount)
    adapter = None if outside else _adapter(attempt["provider"])

    refund = PaymentRefund(
        refundId=new_id("rfd"),
        orderId=order_id,
        attemptId=attempt["attemptId"],
        amountPaise=amount,
        mode=RefundMode(request["mode"]),
        reason=request["reason"],
        requestedBy=actor,
        status=RefundStatus.SUCCESS if outside else RefundStatus.REQUESTED,
        reference=request.get("reference"),
        sends=0 if outside else 1,
    ).to_item()
    operations = [
        {"Put": {"TableName": store.payment_table(tour_id), "Item": refund}},
        _claim_op(found["order"], amount if outside else 0),
        _still_paid_op(tour_id, attempt),
        _event_op(
            tour_id,
            refund,
            timeline.REFUND_SUCCEEDED if outside else timeline.REFUND_REQUESTED,
            actor,
        ),
    ]
    # A bank statement debit can later confirm a refund made outside the gateway.
    operations.append(
        bank_targets.refund_op(tour_id, refund)
        if outside
        else _watch_op(tour_id, refund)
    )
    store.commit(operations)
    audit.log_audit(
        "PAYMENT_REFUND_CREATED",
        actor,
        tourId=tour_id,
        orderId=order_id,
        refundId=refund["refundId"],
    )

    if outside:
        notify.refund_processed(found["order"], refund)
    else:
        _send(tour_id, adapter, attempt, refund)
    stored = records.load_records(tour_id, order_id)
    return 201, {
        "refund": views.staff_refund(_refund_of(stored, refund["refundId"])),
        "order": views.staff_order(stored),
    }


def retry_refund(
    tour_id: str, order_id: str, refund_id: str, actor: str
) -> Dict[str, Any]:
    """Ask the provider again for a ``FAILED`` gateway refund: ``{refund}``."""
    found = _order_records(tour_id, order_id)
    refund = _refund_of(found, refund_id)
    if not refund:
        raise PaymentError("PAYMENT_REFUND_NOT_FOUND", "Refund not found", 404)
    if refund["refundStatus"] != RefundStatus.FAILED.value:
        # Only gateway refunds can fail.
        raise store.state_changed()
    attempt = _attempt_of(found, refund["attemptId"])
    _require_refundable(found, attempt, int(refund["amountPaise"]))
    adapter = _adapter(attempt["provider"])

    changes = {
        "refundStatus": RefundStatus.REQUESTED.value,
        "sends": int(refund.get("sends") or 0) + 1,
    }
    old = ("providerRefundRef", "failureCode")
    retried = {k: v for k, v in refund.items() if k not in old}
    retried.update(changes)
    store.commit(
        [
            records.refund_update_op(
                tour_id, refund, RefundStatus.FAILED.value, changes, remove=old
            ),
            _claim_op(found["order"]),
            _still_paid_op(tour_id, attempt),
            _event_op(tour_id, refund, timeline.REFUND_REQUESTED, actor),
            _watch_op(tour_id, refund),
        ]
    )
    audit.log_audit(
        "PAYMENT_REFUND_RETRIED",
        actor,
        tourId=tour_id,
        orderId=order_id,
        refundId=refund_id,
    )
    _send(tour_id, adapter, attempt, retried)
    stored = records.load_records(tour_id, order_id)
    return {"refund": views.staff_refund(_refund_of(stored, refund_id))}


def apply_refund_event(provider: str, result: GatewayRefundEvent) -> Outcome:
    """Apply a provider's refund result, from a callback or a status query."""
    reference = lookup.provider_refund(provider, result.providerRefundRef)
    if not reference:
        logger.error(
            "Refund result for an unknown reference: provider=%s providerRefundRef=%r",
            provider,
            result.providerRefundRef,
        )
        return Outcome.REFUSED

    tour_id, order_id = reference["tourId"], reference["orderId"]
    for _ in range(_TRIES):
        refund = records.get_record(
            tour_id, order_id, f"REFUND#{reference['refundId']}"
        )
        if not refund or refund.get("providerRefundRef") != result.providerRefundRef:
            # The answer to a request that has been retried since.
            logger.error(
                "Refund result without a refund: orderId=%s refundId=%s status=%s",
                order_id,
                reference["refundId"],
                result.status.value,
            )
            return Outcome.REFUSED
        current = refund["refundStatus"]
        if result.status == GatewayRefundStatus.PENDING or current in (
            RefundStatus.SUCCESS.value,
            result.status.value,
        ):
            return Outcome.UNCHANGED
        if result.amountPaise != refund["amountPaise"]:
            logger.error(
                "Refund amount differs: orderId=%s refundId=%s expected=%s got=%s",
                order_id,
                refund["refundId"],
                refund["amountPaise"],
                result.amountPaise,
            )
            return Outcome.REFUSED
        # A success is recorded even after a failure: the money has moved.
        if _finish(
            tour_id,
            refund,
            RefundStatus(result.status.value),
            timeline.GATEWAY,
            result.failureCode.value if result.failureCode else None,
        ):
            return Outcome.APPLIED
    raise store.state_changed()
