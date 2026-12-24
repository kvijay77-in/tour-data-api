"""Completion bridge: what a provider's payment result does to the order and the event."""

import pytest

import applicant_events
import event_engine
from foundation import event_bridge, notify, store
from foundation.event_bridge import Outcome
from integration.models import GatewayPaymentEvent

# pylint: disable-next=unused-import  # _world is the "world" fixture
from tests.test_payments_orders import (
    JOIN,
    STAMP,
    TOUR,
    _body,
    _items,
    _lookup,
    _of,
    _set,
    _table,
    _world,
    create,
    retry,
)

LATE_DAY = "2026-04-02"


@pytest.fixture(name="bridge")
def _bridge(world, monkeypatch):
    monkeypatch.setenv("RIDER_PROFILE_TABLE", "o-profiles")
    _table(world, "o-profiles", "profileId")
    return world


def _fee_activity(world, **payment):
    """Make the applicant fee move the applicant on, and give the applicant a version."""
    table = world.Table(f"test-stack-Event-{TOUR}")
    definition = table.get_item(Key={"eventId": JOIN})["Item"]
    definition["activities"][0]["payment"].update(
        {"onSuccessStatus": "TOUR_FEE_PAID", **payment}
    )
    table.put_item(Item=definition)
    _applicant_status(world, "CONFIRMED")


def _applicant_status(world, status):
    world.Table(f"test-stack-TourApplicant-{TOUR}").put_item(
        Item={
            "preRegistrationId": "P1",
            "profileId": "PA",
            "status": status,
            "updatedAt": STAMP,
        }
    )


def _applicant(world):
    table = world.Table(f"test-stack-TourApplicant-{TOUR}")
    return table.get_item(Key={"preRegistrationId": "P1"})["Item"]


def _new_order(**kwargs):
    status, data = create(**kwargs)
    assert status == 201
    return data["order"]["orderId"]


def _attempts(world, order_id):
    return _of(_items(world, order_id), "ATTEMPT#")


def _order(world, order_id):
    return _of(_items(world, order_id), "ORDER")[0]


def _result(world, order_id, status="SUCCESS", index=-1, **changes):
    attempt = _attempts(world, order_id)[index]
    success = status == "SUCCESS"
    values = {
        "providerEventId": f"evt-{attempt['attemptId']}-{status}",
        "providerOrderRef": attempt["providerOrderRef"],
        "status": status,
        "amountPaise": int(attempt["amountPaise"]),
        "occurredAt": STAMP,
        "providerTxnRef": f"txn-{attempt['attemptId']}" if success else None,
        "utr": "412345678901" if success else None,
        "maskedVpa": "ri****@okaxis" if success else None,
        "failureCode": None if success else "DECLINED",
    }
    return GatewayPaymentEvent(**{**values, **changes})


def _apply(world, order_id, status="SUCCESS", index=-1, **changes):
    result = _result(world, order_id, status, index, **changes)
    return event_bridge.apply_payment_event("mock", result)


def _records(world):
    return world.Table(f"test-stack-EventActivityLogs-{TOUR}").scan()["Items"]


def _completed(world):
    """Records that count as done, without pending payment entries."""
    return [r for r in _records(world) if r.get("outcome") != "PAYMENT_PENDING"]


def _cases(world):
    found = world.Table("o-reconciliation").scan()["Items"]
    return sorted(item["type"] for item in found if item["pk"].startswith("EXCEPTION#"))


def _watches(world):
    return _lookup(world, "WATCH#")


def test_a_success_pays_the_order_and_records_the_activity(bridge):
    order_id = _new_order()

    assert _apply(bridge, order_id) == Outcome.APPLIED

    order = _order(bridge, order_id)
    assert (order["status"], order["paidPaise"], order["paidAt"]) == (
        "PAID",
        150000,
        STAMP,
    )
    assert order["flags"] == []
    attempt = _attempts(bridge, order_id)[0]
    assert attempt["attemptStatus"] == "SUCCESS"
    assert (attempt["utr"], attempt["maskedVpa"]) == ("412345678901", "ri****@okaxis")
    (record,) = _records(bridge)
    assert (record["method"], record["paymentOrderId"]) == ("PAYMENT", order_id)
    assert (record["riderId"], record["scannedBy"]) == ("R1", "SYSTEM")
    assert "lateCompletion" not in record
    references = {item["refKey"].split("#")[0] for item in _lookup(bridge, "")}
    assert {"PORDER", "PTXN", "UTR"} <= references
    assert not _watches(bridge) and not _cases(bridge)
    timeline = _of(_items(bridge, order_id), "EVT#")
    paid = [item for item in timeline if item["type"] == "PAYMENT_SUCCEEDED"]
    assert (paid[0]["from"], paid[0]["to"]) == ("IN_PROGRESS", "PAID")


def test_an_applicant_moves_on_in_the_same_transaction(bridge, monkeypatch):
    _fee_activity(bridge)
    order_id = _new_order(sub="sub-a", body=_body(JOIN, "ACT-003"))
    written = []
    real = store.transact_write

    def spy(operations):
        written.append(
            sorted(
                list(op.values())[0]["TableName"].replace(f"-{TOUR}", "")
                for op in operations
            )
        )
        real(operations)

    monkeypatch.setattr(store, "transact_write", spy)

    assert _apply(bridge, order_id) == Outcome.APPLIED

    assert len(written) == 1
    assert {
        "test-stack-Payment",
        "test-stack-EventActivityLogs",
        "test-stack-TourApplicant",
        "o-rider-tours",
        "o-lookup",
    } <= set(written[0])
    assert _applicant(bridge)["status"] == "TOUR_FEE_PAID"
    (record,) = _records(bridge)
    assert (record["statusBefore"], record["statusAfter"]) == (
        "CONFIRMED",
        "TOUR_FEE_PAID",
    )
    row = bridge.Table("o-rider-tours").get_item(
        Key={"profileId": "PA", "tourId": TOUR}
    )["Item"]
    assert row["status"] == "TOUR_FEE_PAID"
    assert not _cases(bridge)


def test_a_status_that_cannot_change_is_raised(bridge):
    _fee_activity(bridge)
    order_id = _new_order(sub="sub-a", body=_body(JOIN, "ACT-003"))
    _applicant_status(bridge, "WITHDRAWN")

    assert _apply(bridge, order_id) == Outcome.APPLIED

    assert _order(bridge, order_id)["status"] == "PAID"
    assert _applicant(bridge)["status"] == "WITHDRAWN"
    assert len(_records(bridge)) == 1
    assert _cases(bridge) == ["STATUS_NOT_APPLIED"]


def test_an_activity_that_is_gone_still_takes_the_money(bridge):
    order_id = _new_order()
    bridge.Table(f"test-stack-EventOccurrence-{TOUR}").delete_item(
        Key={"eventId": "EVT-GALA", "dateSeq": "2026-03-01#1"}
    )

    assert _apply(bridge, order_id) == Outcome.APPLIED

    assert _order(bridge, order_id)["status"] == "PAID"
    assert not _completed(bridge)
    assert _cases(bridge) == ["STATUS_NOT_APPLIED"]


def test_a_success_after_the_window_is_late(bridge, monkeypatch):
    order_id = _new_order()
    monkeypatch.setattr(event_engine, "utc_today_iso", lambda: LATE_DAY)

    assert _apply(bridge, order_id) == Outcome.APPLIED

    assert _order(bridge, order_id)["flags"] == ["LATE_COMPLETION"]
    assert _records(bridge)[0]["lateCompletion"] is True
    assert _cases(bridge) == ["LATE_COMPLETION"]


def test_a_second_success_is_kept_as_a_duplicate(bridge):
    order_id = _new_order()
    assert _apply(bridge, order_id, "FAILED") == Outcome.APPLIED
    assert retry(order_id)[0] == 201
    assert _apply(bridge, order_id) == Outcome.APPLIED

    # The first attempt goes through after all.
    assert _apply(bridge, order_id, index=0) == Outcome.APPLIED

    order = _order(bridge, order_id)
    assert (order["status"], order["paidPaise"]) == ("PAID", 300000)
    assert order["flags"] == ["DUPLICATE"]
    first = _attempts(bridge, order_id)[0]
    assert first["attemptStatus"] == "SUCCESS" and "failureCode" not in first
    assert len(_records(bridge)) == 1
    assert _cases(bridge) == ["DUPLICATE_PAYMENT"]


def test_a_late_success_pays_while_a_new_attempt_is_pending(bridge):
    order_id = _new_order()
    _apply(bridge, order_id, "FAILED")
    retry(order_id)

    assert _apply(bridge, order_id, index=0) == Outcome.APPLIED

    assert _order(bridge, order_id)["status"] == "PAID"
    assert [a["attemptStatus"] for a in _attempts(bridge, order_id)] == [
        "SUCCESS",
        "PENDING",
    ]
    assert len(_watches(bridge)) == 1
    # The newer attempt failing afterwards leaves the paid order alone.
    assert _apply(bridge, order_id, "FAILED") == Outcome.APPLIED
    assert _order(bridge, order_id)["status"] == "PAID"


def test_an_existing_record_makes_the_payment_a_duplicate(bridge):
    order_id = _new_order()
    bridge.Table(f"test-stack-EventActivityLogs-{TOUR}").put_item(
        Item={
            "occurrenceId": "EVT-GALA#2026-03-01#1",
            "recordId": "R1#ACT-001#x",
            "riderId": "R1",
            "activityId": "ACT-001",
        }
    )

    assert _apply(bridge, order_id) == Outcome.APPLIED

    order = _order(bridge, order_id)
    assert (order["status"], order["flags"]) == ("PAID", ["DUPLICATE"])
    # The pending entry is closed; only the earlier record counts.
    (closed,) = [r for r in _records(bridge) if r.get("cancelledAt")]
    assert closed["paymentOrderId"] == order_id
    assert len(_records(bridge)) == 2
    assert _cases(bridge) == ["DUPLICATE_PAYMENT"]


def test_the_order_writes_a_pending_entry_that_the_success_completes(bridge):
    order_id = _new_order()
    (pending,) = _records(bridge)
    assert (pending["outcome"], pending["paymentOrderId"], pending["method"]) == (
        "PAYMENT_PENDING",
        order_id,
        "PAYMENT",
    )

    assert _apply(bridge, order_id) == Outcome.APPLIED

    (record,) = _records(bridge)
    assert record["recordId"] == pending["recordId"]
    assert record["outcome"] == "COMPLETED"


@pytest.mark.parametrize("closed", ["EXPIRED", "CANCELLED"])
def test_money_for_a_closed_request_is_an_overpayment(bridge, closed):
    order_id = _new_order()
    _set(bridge, order_id, "ORDER", purpose="REQUEST", status=closed)

    assert _apply(bridge, order_id) == Outcome.APPLIED

    order = _order(bridge, order_id)
    assert (order["status"], order["paidPaise"]) == (closed, 150000)
    assert order["flags"] == ["OVERPAID"] and "paidAt" not in order
    assert not _completed(bridge)
    assert _cases(bridge) == ["OVERPAYMENT"]


def test_a_paid_request_records_no_activity(bridge):
    order_id = _new_order()
    _set(bridge, order_id, "ORDER", purpose="REQUEST")

    assert _apply(bridge, order_id) == Outcome.APPLIED

    assert _order(bridge, order_id)["status"] == "PAID"
    assert not _completed(bridge) and not _cases(bridge)


def test_applying_twice_changes_nothing(bridge):
    order_id = _new_order()
    _apply(bridge, order_id)
    before = _items(bridge, order_id)

    assert _apply(bridge, order_id) == Outcome.UNCHANGED
    assert _apply(bridge, order_id, "FAILED") == Outcome.UNCHANGED
    assert _items(bridge, order_id) == before


@pytest.mark.parametrize(
    "changes", [{"amountPaise": 100}, {"providerOrderRef": "mock_ord_other"}]
)
def test_a_wrong_amount_or_reference_is_refused(bridge, changes):
    order_id = _new_order()
    before = _items(bridge, order_id)

    assert _apply(bridge, order_id, **changes) == Outcome.REFUSED
    assert _items(bridge, order_id) == before
    assert not _completed(bridge)


def test_pending_changes_nothing(bridge):
    order_id = _new_order()

    assert _apply(bridge, order_id, "PENDING") == Outcome.UNCHANGED
    assert _order(bridge, order_id)["status"] == "IN_PROGRESS"


@pytest.mark.parametrize("status", ["FAILED", "EXPIRED"])
def test_an_unsuccessful_attempt_reopens_the_order(bridge, status):
    order_id = _new_order()

    assert _apply(bridge, order_id, status) == Outcome.APPLIED

    attempt = _attempts(bridge, order_id)[0]
    assert (attempt["attemptStatus"], attempt["failureCode"]) == (status, "DECLINED")
    assert _order(bridge, order_id)["status"] == "OPEN"
    assert not _watches(bridge) and not _completed(bridge)


def test_an_expired_request_closes_with_its_failed_attempt(bridge):
    order_id = _new_order()
    _set(bridge, order_id, "ORDER", purpose="REQUEST", expiresAt="2026-01-01T00:00:00Z")

    _apply(bridge, order_id, "FAILED")

    assert _order(bridge, order_id)["status"] == "EXPIRED"


def test_an_unknown_attempt_fails_when_it_expires(bridge):
    order_id = _new_order()
    _set(
        bridge, order_id, _attempts(bridge, order_id)[0]["sk"], attemptStatus="UNKNOWN"
    )

    _apply(bridge, order_id, "EXPIRED")

    assert _attempts(bridge, order_id)[0]["attemptStatus"] == "FAILED"


def test_a_final_answer_stops_watching_an_abandoned_attempt(bridge):
    order_id = _new_order()
    _set(
        bridge, order_id, _attempts(bridge, order_id)[0]["sk"], attemptStatus="EXPIRED"
    )

    assert _apply(bridge, order_id, "FAILED") == Outcome.UNCHANGED

    assert _attempts(bridge, order_id)[0]["attemptStatus"] == "EXPIRED"
    assert not _watches(bridge)


def test_a_concurrent_change_is_read_again(bridge, monkeypatch):
    order_id = _new_order()
    real = store.try_commit
    calls = []

    def lose_once(operations):
        calls.append(operations)
        return False if len(calls) == 1 else real(operations)

    monkeypatch.setattr(store, "try_commit", lose_once)

    assert _apply(bridge, order_id) == Outcome.APPLIED
    assert len(calls) == 2


def test_a_failed_condition_writes_nothing(bridge, monkeypatch):
    """A record written meanwhile by somebody else cancels the whole transaction."""
    _fee_activity(bridge)
    order_id = _new_order(sub="sub-a", body=_body(JOIN, "ACT-003"))
    stale = dict(_applicant(bridge), updatedAt="2026-01-01T00:00:00Z")
    monkeypatch.setattr(
        event_engine.applicant_service, "get_applicant", lambda *_: dict(stale)
    )

    with pytest.raises(Exception) as error:
        _apply(bridge, order_id)

    assert error.value.code == "PAYMENT_STATE_CHANGED"
    assert _order(bridge, order_id)["status"] == "IN_PROGRESS"
    assert not _completed(bridge)


def test_the_rider_is_told_of_the_result(bridge, monkeypatch):
    sent = []
    monkeypatch.setattr(
        notify, "notify", lambda rule, **kwargs: sent.append((rule, kwargs))
    )
    order_id = _new_order()

    _apply(bridge, order_id, "FAILED")
    retry(order_id)
    _apply(bridge, order_id)

    assert [rule for rule, _ in sent] == ["PAYMENT_FAILED", "PAYMENT_SUCCEEDED"]
    context = sent[1][1]["context"]
    assert (context["profileId"], context["amount"], context["utr"]) == (
        "PB",
        "₹1,500.00",
        "412345678901",
    )


def test_notifications_never_fail_the_payment(bridge, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no notifications")

    monkeypatch.setattr(notify, "notify", broken)
    monkeypatch.setattr(applicant_events, "_notify_after_commit", broken)
    _fee_activity(bridge)
    order_id = _new_order(sub="sub-a", body=_body(JOIN, "ACT-003"))

    assert _apply(bridge, order_id) == Outcome.APPLIED
    assert _order(bridge, order_id)["status"] == "PAID"
