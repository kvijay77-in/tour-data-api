"""Offline payments recorded by staff, and standalone payment requests."""

# pylint: disable=unused-argument  # fixtures set up the world

import importlib.util

import pytest

import event_engine
from foundation import lookup, payment_requests, store

# pylint: disable-next=unused-import  # _world and _bridge are fixtures
from tests.test_payments_event_bridge import (
    LATE_DAY,
    _applicant,
    _applicant_status,
    _bridge,
    _cases,
    _fee_activity,
    _completed,
    _records,
)
from tests.test_payments_orders import (
    FUNCTIONS,
    GALA,
    JOIN,
    STAMP,
    TOUR,
    _body,
    _call,
    _definition,
    _items,
    _key,
    _lookup,
    _of,
    _provider,
    _world,
    create,
    retry,
)

EXPIRES = "2099-01-01T00:00:00Z"
ADMIN = "ADMINISTRATOR"


def _handler(name):
    spec = importlib.util.spec_from_file_location(name, FUNCTIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.lambda_handler


OFFLINE = _handler("record_offline_payment")
REQUESTS = _handler("create_payment_requests")
CANCEL = _handler("cancel_payment_request")


def _paid_how(**changes):
    return {
        "method": "CASH",
        "reference": "RCPT-42",
        "paidOn": "2026-03-05",
        **changes,
    }


def _activity_body(participant="R1", kind="TOUR_RIDER", **activity):
    return {
        **_body(**activity),
        "participantType": kind,
        "participantId": participant,
        **_paid_how(),
    }


def offline(body, key=None, groups=ADMIN):
    return _call(OFFLINE, "staff", {"tourId": TOUR}, body, key or _key(), groups=groups)


def offline_for(order_id, **changes):
    return offline({"orderId": order_id, **_paid_how(**changes)})


def _request_body(*participants, **changes):
    participants = participants or (("TOUR_RIDER", "R1"),)
    return {
        "participants": [
            {"participantType": kind, "participantId": pid}
            for kind, pid in participants
        ],
        "title": "Jersey",
        "amountPaise": 150000,
        "expiresAt": EXPIRES,
        **changes,
    }


def request_payment(body=None, key=None, groups=ADMIN):
    return _call(
        REQUESTS,
        "staff",
        {"tourId": TOUR},
        body or _request_body(),
        key or _key(),
        groups=groups,
    )


def cancel(order_id, body=None, groups=ADMIN):
    path = {"tourId": TOUR, "orderId": order_id}
    return _call(CANCEL, "staff", path, body or {}, groups=groups)


def _tour(world, **changes):
    table = world.Table("o-tour-master")
    item = table.get_item(Key={"tourId": TOUR})["Item"]
    table.put_item(Item={**item, **changes})


def _order_item(world, order_id):
    return _of(_items(world, order_id), "ORDER")[0]


def _orders(world):
    items = world.Table(f"test-stack-Payment-{TOUR}").scan()["Items"]
    return [item for item in items if item["sk"] == "ORDER"]


# ----------------------------------------------------------------------------
# Offline payments
# ----------------------------------------------------------------------------


def test_offline_payment_completes_the_activity(bridge):
    status, data = offline(_activity_body())

    assert status == 201
    order = data["order"]
    assert (order["status"], order["paidPaise"], order["profileId"]) == (
        "PAID",
        150000,
        "PB",
    )
    attempt = order["latestAttempt"]
    assert (attempt["channel"], attempt["status"], attempt["provider"]) == (
        "OFFLINE",
        "SUCCESS",
        None,
    )
    assert (attempt["offlineMethod"], attempt["offlineReference"]) == (
        "CASH",
        "RCPT-42",
    )
    (record,) = _records(bridge)
    assert (record["method"], record["paymentOrderId"]) == ("MANUAL", order["orderId"])
    assert (record["riderId"], record["scannedBy"]) == ("R1", "staff")
    assert "lateCompletion" not in record
    items = _items(bridge, order["orderId"])
    assert [(event["type"], event["actor"]) for event in _of(items, "EVT#")] == [
        ("ORDER_CREATED", "staff"),
        ("PAYMENT_SUCCEEDED", "staff"),
    ]
    assert _definition(bridge)["paymentLockedActivityIds"] == ["ACT-001"]
    assert not _lookup(bridge, "UTR#") and not _lookup(bridge, "WATCH#")


def test_offline_payment_ignores_the_switch(bridge):
    _tour(bridge, paymentsEnabled=False)

    assert offline(_activity_body())[0] == 201


def test_a_bank_transfer_utr_can_be_looked_up(bridge):
    body = {**_activity_body(), "method": "BANK_TRANSFER", "reference": "412345678901"}

    status, data = offline(body)

    assert status == 201
    assert data["order"]["latestAttempt"]["utr"] == "412345678901"
    (reference,) = _lookup(bridge, "UTR#412345678901")
    assert reference["orderId"] == data["order"]["orderId"]


def test_an_applicant_moves_on(bridge):
    _fee_activity(bridge)

    status, _ = offline(
        _activity_body("P1", "APPLICANT", event_id=JOIN, activity_id="ACT-003")
    )

    assert status == 201
    assert _applicant(bridge)["status"] == "TOUR_FEE_PAID"


def test_a_payment_after_the_window_is_flagged_late(bridge, monkeypatch):
    monkeypatch.setattr(event_engine, "utc_today_iso", lambda: LATE_DAY)

    status, data = offline(_activity_body())

    assert status == 201
    assert data["order"]["flags"] == ["LATE_COMPLETION"]
    assert _records(bridge)[0]["lateCompletion"] is True
    assert _cases(bridge) == ["LATE_COMPLETION"]


def test_a_payment_before_the_window_is_not_late(bridge, monkeypatch):
    monkeypatch.setattr(event_engine, "utc_today_iso", lambda: "2026-02-20")

    status, data = offline(_activity_body())

    assert (status, data["order"]["flags"]) == (201, [])


def test_a_repeated_key_returns_the_first_result(bridge):
    key = _key()

    first = offline(_activity_body(), key)

    assert offline(_activity_body(), key) == first
    assert len(_records(bridge)) == 1
    assert offline(_activity_body()) == (409, "ALREADY_PAID")


def test_a_failed_online_order_is_paid_offline(bridge):
    order_id = create()[1]["order"]["orderId"]
    _provider(bridge, order_id, status="FAILED", failureCode="DECLINED")

    status, data = offline_for(order_id)

    assert status == 201
    assert data["order"]["latestAttempt"]["channel"] == "OFFLINE"
    assert not _lookup(bridge, "WATCH#")


def test_no_offline_payment_while_an_online_one_is_pending(bridge):
    order_id = create()[1]["order"]["orderId"]

    assert offline_for(order_id) == (409, "PAYMENT_IN_PROGRESS")
    assert offline(_activity_body()) == (409, "PAYMENT_IN_PROGRESS")
    assert _order_item(bridge, order_id)["status"] == "IN_PROGRESS"
    assert not _completed(bridge)


def test_an_online_success_found_first_is_not_taken_twice(bridge):
    order_id = create()[1]["order"]["orderId"]
    _provider(bridge, order_id, status="SUCCESS", succeedsAt=STAMP)

    assert offline_for(order_id) == (409, "ALREADY_PAID")
    assert _order_item(bridge, order_id)["paidPaise"] == 150000
    assert _records(bridge)[0]["method"] == "PAYMENT"


def test_a_concurrent_change_writes_nothing(bridge, monkeypatch):
    monkeypatch.setattr(store, "try_commit", lambda operations: False)

    assert offline(_activity_body()) == (409, "PAYMENT_STATE_CHANGED")


@pytest.mark.parametrize(
    "body, expected",
    [
        (_activity_body("R9"), (404, "RIDER_NOT_FOUND")),
        (_activity_body("R1", "APPLICANT"), (400, "VALIDATION_ERROR")),
        (_activity_body(activity_id="ACT-002"), (409, "PAYMENT_NOT_REQUIRED")),
        (
            _activity_body("P9", "APPLICANT", event_id=JOIN, activity_id="ACT-003"),
            (404, "PARTICIPANT_NOT_FOUND"),
        ),
    ],
)
def test_record_rules_apply(bridge, body, expected):
    assert offline(body) == expected
    assert not _records(bridge)


def test_applicant_status_eligibility_applies(bridge):
    _applicant_status(bridge, "PRE_REGISTERED")
    body = _activity_body("P1", "APPLICANT", event_id=JOIN, activity_id="ACT-003")

    assert offline(body) == (403, "PARTICIPANT_STATUS_NOT_ELIGIBLE")


def test_the_occurrence_must_be_active(bridge):
    bridge.Table(f"test-stack-EventOccurrence-{TOUR}").update_item(
        Key={"eventId": GALA, "dateSeq": "2026-03-01#1"},
        UpdateExpression="SET #status = :done",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":done": "COMPLETED"},
    )

    assert offline(_activity_body()) == (409, "OCCURRENCE_NOT_ACTIVE")


@pytest.mark.parametrize(
    "change",
    [
        {"method": "CARD"},
        {"reference": "  "},
        {"reference": "x" * 101},
        {"paidOn": "2099-01-01"},
        {"paidOn": "2026-02-30"},
        {"amountPaise": "1"},
        {"orderId": "ord_1"},
    ],
)
def test_offline_body_validation(bridge, change):
    assert offline({**_activity_body(), **change}) == (400, "VALIDATION_ERROR")


def test_unknown_order_and_permission(bridge):
    assert offline_for("ord_missing") == (404, "PAYMENT_ORDER_NOT_FOUND")
    assert offline(_activity_body(), groups="SUPER_USER")[0] == 403


def test_an_archived_tour_takes_no_payment(bridge):
    _tour(bridge, status="ARCHIVED")

    assert offline(_activity_body()) == (409, "TOUR_NOT_PROVISIONED")


# ----------------------------------------------------------------------------
# Payment requests
# ----------------------------------------------------------------------------


def test_requests_create_one_open_order_each(bridge):
    body = _request_body(("TOUR_RIDER", "R1"), ("APPLICANT", "P1"), notes="Size M")

    status, data = request_payment(body)

    assert status == 201
    orders = data["orders"]
    assert [o["participantId"] for o in orders] == ["R1", "P1"]
    assert [o["profileId"] for o in orders] == ["PB", "PA"]
    assert {(o["purpose"], o["status"], o["notes"]) for o in orders} == {
        ("REQUEST", "OPEN", "Size M")
    }
    assert orders[0]["eventId"] is None and orders[0]["expiresAt"] == EXPIRES
    watches = _lookup(bridge, "WATCH#EXPIRY#")
    assert {(w["pendingShard"], w["nextCheckAt"]) for w in watches} == {
        ("WATCH", EXPIRES)
    }
    assert not _definition(bridge).get("paymentLockedAt")


def test_a_replayed_request_returns_the_same_orders(bridge):
    key = _key()
    body = _request_body(notes="Size M")

    first = request_payment(body, key)

    assert request_payment(body, key) == first
    assert len(_orders(bridge)) == 1
    stored = _lookup(bridge, "IDEM#staff#")[0]["result"]
    assert "Size M" not in stored


def test_a_retry_after_a_partial_failure_adds_no_second_order(bridge, monkeypatch):
    key = _key()
    body = _request_body(("TOUR_RIDER", "R1"), ("TOUR_RIDER", "R2"))
    real = lookup.watch_expiry_op
    calls = []

    def fail_second(*args):
        calls.append(args)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return real(*args)

    monkeypatch.setattr(lookup, "watch_expiry_op", fail_second)
    assert request_payment(body, key)[0] == 500
    assert len(_orders(bridge)) == 1

    status, data = request_payment(body, key)

    assert status == 201
    assert len(data["orders"]) == len(_orders(bridge)) == 2


def test_an_unknown_participant_writes_nothing(bridge):
    body = _request_body(("TOUR_RIDER", "R1"), ("TOUR_RIDER", "R9"))

    assert request_payment(body) == (404, "PARTICIPANT_NOT_FOUND")
    assert not _orders(bridge)


@pytest.mark.parametrize(
    "change",
    [
        {"participants": []},
        {"participants": [{"participantType": "TOUR_RIDER"}]},
        {"participants": [{"participantType": "STAFF", "participantId": "R1"}]},
        {"participants": _request_body()["participants"] * 2},
        {"title": ""},
        {"title": "x" * 101},
        {"notes": "x" * 501},
        {"amountPaise": 99},
        {"amountPaise": 1.5},
        {"amountPaise": 50000001},
        {"expiresAt": "2020-01-01T00:00:00Z"},
        {"expiresAt": "tomorrow"},
        {"currency": "USD"},
    ],
)
def test_request_validation(bridge, change):
    assert request_payment(_request_body(**change)) == (400, "VALIDATION_ERROR")
    assert not _orders(bridge)


def test_requests_need_payments_and_an_open_tour(bridge):
    _tour(bridge, status="PLANNING")
    assert request_payment() == (409, "TOUR_NOT_OPEN_FOR_REQUESTS")
    _tour(bridge, status="OPEN", paymentsEnabled=False)
    assert request_payment() == (409, "PAYMENTS_DISABLED")
    assert request_payment(groups="SUPER_USER")[0] == 403


def test_a_request_is_limited_to_two_hundred_participants():
    many = [("TOUR_RIDER", f"R{n}") for n in range(1, 202)]

    with pytest.raises(Exception, match="1 to 200"):
        payment_requests.validate_request(_request_body(*many))


def test_an_online_payment_of_a_request_ends_its_expiry_watch(bridge):
    order_id = request_payment()[1]["orders"][0]["orderId"]
    assert retry(order_id)[0] == 201
    _provider(bridge, order_id, status="SUCCESS", succeedsAt=STAMP)

    assert retry(order_id) == (409, "ALREADY_PAID")

    assert _order_item(bridge, order_id)["status"] == "PAID"
    assert not _lookup(bridge, "WATCH#")


def test_a_request_is_paid_offline_when_payments_are_off(bridge):
    order_id = request_payment()[1]["orders"][0]["orderId"]
    _tour(bridge, paymentsEnabled=False)

    status, data = offline_for(order_id)

    assert (status, data["order"]["status"]) == (201, "PAID")
    assert not _records(bridge)
    assert not _lookup(bridge, "WATCH#")


def test_an_expired_request_is_not_paid_offline(bridge):
    order_id = request_payment()[1]["orders"][0]["orderId"]
    bridge.Table(f"test-stack-Payment-{TOUR}").update_item(
        Key={"orderId": order_id, "sk": "ORDER"},
        UpdateExpression="SET expiresAt = :past",
        ExpressionAttributeValues={":past": STAMP},
    )

    assert offline_for(order_id) == (409, "ORDER_NOT_PAYABLE")


def test_an_open_request_is_cancelled(bridge):
    order_id = request_payment()[1]["orders"][0]["orderId"]

    status, data = cancel(order_id, {"reason": "Raised by mistake"})

    assert (status, data["order"]["status"]) == (200, "CANCELLED")
    item = _order_item(bridge, order_id)
    assert (item["cancelReason"], item["cancelledBy"]) == ("Raised by mistake", "staff")
    events = _of(_items(bridge, order_id), "EVT#")
    assert events[-1]["type"] == "REQUEST_CANCELLED" and "details" not in events[-1]
    assert not _lookup(bridge, "WATCH#")
    assert cancel(order_id) == (409, "REQUEST_NOT_CANCELLABLE")
    assert offline_for(order_id) == (409, "ORDER_NOT_PAYABLE")


def test_what_cannot_be_cancelled(bridge):
    order_id = request_payment()[1]["orders"][0]["orderId"]
    assert retry(order_id)[0] == 201

    assert cancel(order_id) == (409, "REQUEST_NOT_CANCELLABLE")
    activity_order = create("sub-c")[1]["order"]["orderId"]
    assert cancel(activity_order) == (409, "REQUEST_NOT_CANCELLABLE")
    assert cancel("ord_missing") == (404, "PAYMENT_ORDER_NOT_FOUND")
    assert cancel(order_id, {"reason": "x" * 501}) == (400, "VALIDATION_ERROR")
    assert cancel(order_id, groups="SUPER_USER")[0] == 403
