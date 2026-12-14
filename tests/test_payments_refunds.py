"""Refunds through the gateway or outside it, and bank reversals and disputes."""

# pylint: disable=unused-argument  # fixtures set up the world

from datetime import timedelta

import pytest

from foundation import metrics, records, refunds, reversals
from foundation.event_bridge import Outcome
from gateway.mock import state
from gateway.mock.adapter import Adapter
from integration.models import (
    GatewayRefundEvent,
    GatewayReversalEvent,
)

# pylint: disable-next=unused-import  # _world and _bridge are fixtures
from tests.test_payments_event_bridge import (
    _apply,
    _attempts,
    _bridge,
    _cases,
    _new_order,
    _order,
    _records,
)
from tests.test_payments_offline_requests import _activity_body, _handler, offline

# pylint: disable-next=unused-import  # _world is the "world" fixture
from tests.test_payments_orders import (
    STAMP,
    TOUR,
    _call,
    _items,
    _key,
    _lookup,
    _of,
    _provider,
    _world,
    create,
    get,
    retry,
)

REFUND = _handler("create_payment_refund")
RETRY = _handler("retry_payment_refund")
ADMIN = "ADMINISTRATOR"
AMOUNT = 150000


@pytest.fixture(name="sent")
def _sent(monkeypatch):
    """The notifications of refunds and reversals."""
    found = []
    for module, name in (
        (refunds.notify, "refund_processed"),
        (refunds.notify, "refund_failed"),
        (reversals.notify, "payment_reversed"),
    ):
        monkeypatch.setattr(module, name, lambda *_, name=name: found.append(name))
    return found


def _paid(world):
    order_id = _new_order()
    assert _apply(world, order_id) == Outcome.APPLIED
    return order_id


def _body(amount=50000, mode="GATEWAY", **changes):
    body = {"amountPaise": amount, "reason": "Room downgrade", "mode": mode}
    if mode == "OUTSIDE_GATEWAY":
        body["reference"] = "UTR-1"
    return {**body, **changes}


def _refund(order_id, body=None, key=None, groups=ADMIN):
    path = {"tourId": TOUR, "orderId": order_id}
    return _call(REFUND, "staff", path, body or _body(), key or _key(), groups=groups)


def _retry(order_id, refund_id, groups=ADMIN):
    path = {"tourId": TOUR, "orderId": order_id, "refundId": refund_id}
    return _call(RETRY, "staff", path, groups=groups)


def _stored(world, order_id, index=-1):
    return _of(_items(world, order_id), "REFUND#")[index]


def _result(world, order_id, monkeypatch):
    """What the provider says about the newest refund once its delay has passed."""
    ref = _stored(world, order_id)["providerRefundRef"]
    later = state.now_utc() + timedelta(minutes=5)
    with monkeypatch.context() as patch:
        patch.setattr(state, "now_utc", lambda: later)
        return Adapter().query_refund(ref)


def _resolve(world, order_id, monkeypatch):
    result = _result(world, order_id, monkeypatch)
    return refunds.apply_refund_event("mock", result)


def _event_types(world, order_id):
    return [event["type"] for event in _of(_items(world, order_id), "EVT#")]


# ----------------------------------------------------------------------------
# Gateway refunds
# ----------------------------------------------------------------------------


def test_a_gateway_refund_is_pending_until_the_provider_answers(
    bridge, monkeypatch, sent
):
    order_id = _paid(bridge)

    status, data = _refund(order_id)

    assert status == 201
    refund = data["refund"]
    assert (refund["status"], refund["reason"], refund["requestedBy"]) == (
        "PENDING",
        "Room downgrade",
        "staff",
    )
    assert refund["attemptId"] == _attempts(bridge, order_id)[0]["attemptId"]
    assert (data["order"]["refundedPaise"], data["order"]["displayStatus"]) == (
        0,
        "PAID",
    )
    (watch,) = _lookup(bridge, "WATCH#REFUND#")
    assert watch["refundId"] == refund["refundId"]
    (reference,) = _lookup(bridge, "PREFUND#mock#")
    assert (reference["orderId"], reference["refundId"]) == (
        order_id,
        refund["refundId"],
    )
    assert _event_types(bridge, order_id)[-2:] == ["REFUND_REQUESTED", "REFUND_PENDING"]
    assert not sent

    assert _resolve(bridge, order_id, monkeypatch) == Outcome.APPLIED

    order = get(order_id)[1]["order"]
    assert (order["status"], order["displayStatus"], order["refundedPaise"]) == (
        "PAID",
        "PARTLY_REFUNDED",
        50000,
    )
    assert _stored(bridge, order_id)["refundStatus"] == "SUCCESS"
    assert not _lookup(bridge, "WATCH#")
    assert sent == ["refund_processed"]
    # A refund never undoes the activity.
    assert len(_records(bridge)) == 1
    assert _resolve(bridge, order_id, monkeypatch) == Outcome.UNCHANGED
    assert _order(bridge, order_id)["refundedPaise"] == 50000


def test_a_failed_refund_is_raised_and_retried(bridge, monkeypatch, sent):
    order_id = _paid(bridge)
    _provider(bridge, order_id, refundFails=True)
    refund_id = _refund(order_id, _body(AMOUNT))[1]["refund"]["refundId"]
    first = _result(bridge, order_id, monkeypatch)

    assert refunds.apply_refund_event("mock", first) == Outcome.APPLIED

    assert _stored(bridge, order_id)["refundStatus"] == "FAILED"
    assert _cases(bridge) == ["REFUND_FAILED"]
    assert not _lookup(bridge, "WATCH#")
    assert sent == ["refund_failed"]

    status, data = _retry(order_id, refund_id)

    assert status == 200
    assert (data["refund"]["refundId"], data["refund"]["status"]) == (
        refund_id,
        "PENDING",
    )
    assert _stored(bridge, order_id)["providerRefundRef"] != first.providerRefundRef
    assert len(_lookup(bridge, "WATCH#REFUND#")) == 1
    # The answer to the first request no longer applies.
    assert refunds.apply_refund_event("mock", first) == Outcome.REFUSED
    assert _retry(order_id, refund_id) == (409, "PAYMENT_STATE_CHANGED")

    assert _resolve(bridge, order_id, monkeypatch) == Outcome.APPLIED
    assert _cases(bridge) == ["REFUND_FAILED", "REFUND_FAILED"]
    assert _order(bridge, order_id)["refundedPaise"] == 0


def test_each_failed_refund_is_counted_for_the_alarm(bridge, monkeypatch):
    counted = []
    monkeypatch.setattr(metrics, "count", lambda name, value=1: counted.append(name))
    order_id = _paid(bridge)
    _provider(bridge, order_id, refundFails=True)
    _refund(order_id)
    failed = _result(bridge, order_id, monkeypatch)

    refunds.apply_refund_event("mock", failed)
    # A repeat of the same answer changes nothing and is not counted again.
    refunds.apply_refund_event("mock", failed)

    assert counted == [metrics.REFUND_FAILURE]


def test_a_success_after_a_failure_is_recorded(bridge, monkeypatch):
    order_id = _paid(bridge)
    _provider(bridge, order_id, refundFails=True)
    _refund(order_id)
    failed = _result(bridge, order_id, monkeypatch)
    refunds.apply_refund_event("mock", failed)

    success = GatewayRefundEvent(
        "late",
        failed.providerRefundRef,
        failed.providerOrderRef,
        "SUCCESS",
        50000,
        STAMP,
    )

    assert refunds.apply_refund_event("mock", success) == Outcome.APPLIED
    refund = _stored(bridge, order_id)
    assert refund["refundStatus"] == "SUCCESS" and "failureCode" not in refund
    assert _order(bridge, order_id)["refundedPaise"] == 50000


def test_a_refund_request_the_provider_rejects_is_failed(bridge, monkeypatch, sent):
    order_id = _paid(bridge)

    def refuse(*_):
        raise OSError("unreachable")

    with monkeypatch.context() as patch:
        patch.setattr(Adapter, "refund", refuse)
        status, data = _refund(order_id)

    assert (status, data["refund"]["status"]) == (201, "FAILED")
    assert _stored(bridge, order_id)["failureCode"] == "GATEWAY_ERROR"
    assert _cases(bridge) == ["REFUND_FAILED"]
    assert not _lookup(bridge, "WATCH#")
    assert sent == ["refund_failed"]
    assert _retry(order_id, data["refund"]["refundId"])[1]["refund"]["status"] == (
        "PENDING"
    )


def test_an_unusable_refund_result_changes_nothing(bridge, monkeypatch):
    order_id = _paid(bridge)
    _refund(order_id)
    result = _result(bridge, order_id, monkeypatch)
    unknown = GatewayRefundEvent("e", "other", "ord", "SUCCESS", 50000, STAMP)
    wrong = GatewayRefundEvent(
        "e", result.providerRefundRef, "ord", "SUCCESS", 1, STAMP
    )

    assert refunds.apply_refund_event("mock", unknown) == Outcome.REFUSED
    assert refunds.apply_refund_event("mock", wrong) == Outcome.REFUSED
    assert _stored(bridge, order_id)["refundStatus"] == "PENDING"


# ----------------------------------------------------------------------------
# Amounts, modes and requests
# ----------------------------------------------------------------------------


def test_pending_and_successful_refunds_limit_the_amount(bridge, monkeypatch):
    order_id = _paid(bridge)
    _refund(order_id, _body(100000))

    assert _refund(order_id, _body(50001)) == (422, "REFUND_EXCEEDS_PAID")
    assert _refund(order_id, _body(50000, "OUTSIDE_GATEWAY"))[0] == 201
    assert _refund(order_id, _body(1)) == (422, "REFUND_EXCEEDS_PAID")


def test_an_outside_refund_succeeds_at_once(bridge, sent):
    order_id = _paid(bridge)

    status, data = _refund(order_id, _body(AMOUNT, "OUTSIDE_GATEWAY"))

    assert status == 201
    assert (data["refund"]["status"], data["refund"]["reference"]) == (
        "SUCCESS",
        "UTR-1",
    )
    assert (data["order"]["displayStatus"], data["order"]["refundedPaise"]) == (
        "REFUNDED",
        AMOUNT,
    )
    assert not _lookup(bridge, "WATCH#") and not _lookup(bridge, "PREFUND#")
    assert sent == ["refund_processed"]


def test_an_offline_payment_is_refunded_outside_the_gateway(bridge):
    order_id = offline(_activity_body())[1]["order"]["orderId"]

    assert _refund(order_id) == (422, "REFUND_MODE_NOT_ALLOWED")
    assert _refund(order_id, _body(mode="OUTSIDE_GATEWAY"))[0] == 201


def test_a_duplicate_payment_is_refunded_by_attempt(bridge):
    order_id = offline(_activity_body("R2"))[1]["order"]["orderId"]
    paid_order = _new_order()
    # The first attempt is given up, the second pays, then the first succeeds too.
    _apply(bridge, paid_order, "FAILED")
    assert retry(paid_order)[0] == 201
    _apply(bridge, paid_order)
    _apply(bridge, paid_order, index=0, utr="999999999999")
    first, second = [a["attemptId"] for a in _attempts(bridge, paid_order)]

    by_default = _refund(paid_order, _body(AMOUNT))[1]["refund"]
    duplicate = _refund(paid_order, _body(AMOUNT, attemptId=first))[1]["refund"]

    assert (by_default["attemptId"], duplicate["attemptId"]) == (second, first)
    assert get(paid_order)[1]["order"]["latestAttempt"]["attemptId"] == second
    assert _refund(order_id, _body(attemptId=first)) == (400, "VALIDATION_ERROR")


def test_refunds_work_while_payments_are_off(bridge):
    order_id = _paid(bridge)
    table = bridge.Table("o-tour-master")
    tour = table.get_item(Key={"tourId": TOUR})["Item"]
    table.put_item(Item={**tour, "paymentsEnabled": False})

    assert _refund(order_id)[0] == 201


def test_two_refunds_at_once_cannot_take_the_same_money(bridge, monkeypatch):
    order_id = _paid(bridge)
    stale = records.load_records(TOUR, order_id)
    assert _refund(order_id, _body(AMOUNT))[0] == 201
    monkeypatch.setattr(records, "load_records", lambda *_: stale)

    assert _refund(order_id, _body(AMOUNT)) == (409, "PAYMENT_STATE_CHANGED")
    assert len(_of(_items(bridge, order_id), "REFUND#")) == 1


def test_a_repeated_key_refunds_once(bridge):
    order_id = _paid(bridge)
    key = _key()

    first = _refund(order_id, key=key)

    assert _refund(order_id, key=key) == first
    assert len(_of(_items(bridge, order_id), "REFUND#")) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"amountPaise": 100, "mode": "GATEWAY"},
        _body(0),
        _body(1.5),
        _body(mode="CASH"),
        _body(reason=" "),
        _body(reference="UTR-1"),
        {"amountPaise": 100, "reason": "x", "mode": "OUTSIDE_GATEWAY"},
        _body(extra=1),
        _body(attemptId="a#b"),
    ],
)
def test_refund_validation(bridge, body):
    assert _refund(_paid(bridge), body) == (400, "VALIDATION_ERROR")


def test_refunds_of_nothing_and_by_others_are_rejected(bridge):
    order_id = _new_order()

    assert _refund(order_id) == (422, "REFUND_EXCEEDS_PAID")
    assert _refund("ord_other") == (404, "PAYMENT_ORDER_NOT_FOUND")
    assert _refund(order_id, groups="SUPER_USER") == (403, "FORBIDDEN")
    assert _retry(order_id, "rfd_other") == (404, "PAYMENT_REFUND_NOT_FOUND")
    assert _retry(order_id, "rfd_other", groups="RIDER") == (403, "FORBIDDEN")


# ----------------------------------------------------------------------------
# Reversals and disputes
# ----------------------------------------------------------------------------


def _reversal(world, order_id, status="REVERSED", kind="REVERSAL", index=0, **changes):
    attempt = _attempts(world, order_id)[index]
    values = {
        "providerEventId": f"rev-{attempt['attemptId']}-{status}",
        "providerReversalRef": f"rev-{attempt['attemptId']}",
        "providerOrderRef": attempt["providerOrderRef"],
        "type": kind,
        "status": status,
        "amountPaise": int(attempt["amountPaise"]),
        "occurredAt": STAMP,
        **changes,
    }
    return reversals.apply_reversal_event("mock", GatewayReversalEvent(**values))


def test_a_reversal_takes_the_money_and_keeps_the_record(bridge, sent):
    order_id = _paid(bridge)

    assert _reversal(bridge, order_id) == Outcome.APPLIED

    order = _order(bridge, order_id)
    assert (order["status"], order["paidPaise"]) == ("REVERSED", 0)
    assert _attempts(bridge, order_id)[0]["attemptStatus"] == "REVERSED"
    (reversal,) = _of(_items(bridge, order_id), "REVERSAL#")
    assert (reversal["reversalStatus"], reversal["amountPaise"]) == ("REVERSED", AMOUNT)
    assert _cases(bridge) == ["REVERSAL"]
    assert _event_types(bridge, order_id)[-1] == "REVERSAL_RECORDED"
    assert len(_records(bridge)) == 1
    assert sent == ["payment_reversed"]
    assert create() == (409, "ORDER_NOT_PAYABLE")
    assert _refund(order_id) == (422, "REFUND_EXCEEDS_PAID")

    assert _reversal(bridge, order_id) == Outcome.UNCHANGED
    assert _order(bridge, order_id)["paidPaise"] == 0


@pytest.mark.parametrize(
    "outcome, order_status, paid", [("LOST", "REVERSED", 0), ("WON", "PAID", AMOUNT)]
)
def test_a_dispute_changes_the_order_only_when_lost(
    bridge, sent, outcome, order_status, paid
):
    order_id = _paid(bridge)

    assert _reversal(bridge, order_id, "OPEN", "DISPUTE") == Outcome.APPLIED
    assert _order(bridge, order_id)["status"] == "PAID"
    assert not sent

    assert _reversal(bridge, order_id, outcome, "DISPUTE") == Outcome.APPLIED

    order = _order(bridge, order_id)
    assert (order["status"], order["paidPaise"]) == (order_status, paid)
    assert _cases(bridge) == ["DISPUTE"]
    assert len(_of(_items(bridge, order_id), "REVERSAL#")) == 1
    assert _reversal(bridge, order_id, "OPEN", "DISPUTE") == Outcome.UNCHANGED


def test_a_reversed_payment_of_a_twice_paid_order_leaves_it_paid(bridge):
    order_id = _new_order()
    _apply(bridge, order_id, "FAILED")
    assert retry(order_id)[0] == 201
    _apply(bridge, order_id)
    _apply(bridge, order_id, index=0, utr="999999999999")

    assert _reversal(bridge, order_id, index=1) == Outcome.APPLIED

    order = _order(bridge, order_id)
    assert (order["status"], order["paidPaise"]) == ("PAID", AMOUNT)
    latest = get(order_id)[1]["order"]["latestAttempt"]
    assert latest["attemptId"] == _attempts(bridge, order_id)[0]["attemptId"]


def test_an_unusable_reversal_changes_nothing(bridge):
    order_id = _paid(bridge)

    assert _reversal(bridge, order_id, providerOrderRef="x") == Outcome.REFUSED
    assert _reversal(bridge, order_id, amountPaise=AMOUNT + 1) == Outcome.REFUSED
    assert _order(bridge, order_id)["status"] == "PAID"
    assert not _of(_items(bridge, order_id), "REVERSAL#")
