"""Payment notifications: rules, request and exception alerts, and due reminders."""

# pylint: disable=unused-argument  # fixtures set up the world
# pylint: disable=unused-import  # _world and _bridge are fixtures

import importlib.util
from pathlib import Path

import pytest

import notification_service
from foundation import exceptions, notify, reminders

from tests.test_payments_event_bridge import (
    _applicant_status,
    _apply,
    _bridge,
    _new_order,
)
from tests.test_payments_offline_requests import (
    _order_item,
    _request_body,
    _tour,
    cancel,
    offline,
    request_payment,
    _activity_body,
)
from tests.test_payments_orders import (
    GALA,
    JOIN,
    TOUR,
    _body,
    _call,
    _handler,
    _key,
    _set,
    _table,
    _world,
    retry,
)
from tests.test_payments_refunds import _reversal

REMIND = _handler("send_payment_reminder")
RIDERS = "o-rider-inbox"
STAFF = "o-mgmt-inbox"
ADMINS = "GROUP#ADMINISTRATOR"


def _seed_script():
    path = Path(__file__).resolve().parents[1] / "scripts"
    spec = importlib.util.spec_from_file_location(
        "seed_notification_rules", path / "seed_notification_rules.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(name="inbox")
def _inbox(bridge, monkeypatch):
    """The seeded rules and both inboxes, so notifications are really written."""
    monkeypatch.setenv("NOTIFICATION_RULE_TABLE", "o-rules")
    monkeypatch.setenv("RIDER_NOTIFICATION_TABLE", RIDERS)
    monkeypatch.setenv("MGMT_NOTIFICATION_TABLE", STAFF)
    monkeypatch.setattr(notification_service, "dynamodb", bridge)
    monkeypatch.setattr(notification_service, "_RULE_CACHE", {})
    monkeypatch.setattr(notification_service, "_NOTIFICATION_LIMITS_CACHE", {})
    _table(bridge, "o-rules", "ruleId")
    _table(bridge, RIDERS, "audience", "sk")
    _table(bridge, STAFF, "audience", "sk")
    seed = _seed_script()
    # pylint: disable-next=protected-access
    for rule in seed._default_rules("2026-03-10T09:00:00Z"):
        bridge.Table("o-rules").put_item(Item=rule)
    return bridge


def _sent(world, table=RIDERS):
    """``(ruleId, audience)`` of every inbox item, oldest first."""
    items = sorted(world.Table(table).scan()["Items"], key=lambda item: item["sk"])
    for item in items:
        # Every placeholder of the seeded templates has a value.
        assert "{" not in item["title"] + item["body"], item["ruleId"]
    return [(item["ruleId"], item["audience"]) for item in items]


def _rules(world, table=RIDERS):
    return sorted(rule for rule, _ in _sent(world, table))


def _remind(body, groups="ADMINISTRATOR"):
    return _call(REMIND, "staff", {"tourId": TOUR}, body, groups=groups)


def _activity(event_id=GALA, activity_id="ACT-001"):
    return {"eventId": event_id, "activityId": activity_id}


def _request(*participants, **changes):
    status, data = request_payment(_request_body(*participants, **changes))
    assert status == 201
    return [order["orderId"] for order in data["orders"]]


# ----------------------------------------------------------------------------
# Requests
# ----------------------------------------------------------------------------


def test_each_participant_is_told_of_a_request_once(inbox):
    body = _request_body(("TOUR_RIDER", "R1"), ("APPLICANT", "P1"))

    key = _key()

    assert request_payment(body, key)[0] == 201
    assert request_payment(body, key)[0] == 201

    assert sorted(_sent(inbox)) == [
        ("PAYMENT_REQUESTED", "PROFILE#PA"),
        ("PAYMENT_REQUESTED", "PROFILE#PB"),
    ]


def test_a_cancelled_request_is_announced(inbox):
    (order_id,) = _request(("TOUR_RIDER", "R1"))

    assert cancel(order_id, {"reason": "Raised by mistake"})[0] == 200

    assert _rules(inbox) == ["PAYMENT_REQUESTED", "PAYMENT_REQUEST_CANCELLED"]
    bodies = [item["body"] for item in inbox.Table(RIDERS).scan()["Items"]]
    # The reason is for staff; no seeded template shows it.
    assert not any("mistake" in body for body in bodies)


def test_a_success_and_a_failure_are_delivered(inbox):
    order_id = _new_order()
    _apply(inbox, order_id, "FAILED")
    retry(order_id)
    _apply(inbox, order_id)

    assert _rules(inbox) == ["PAYMENT_FAILED", "PAYMENT_SUCCEEDED"]
    assert not _sent(inbox, STAFF)


def test_a_target_names_the_order_to_open(inbox):
    order_id = _new_order()
    _apply(inbox, order_id)
    assert _remind(_activity())[0] == 200

    params = {
        item["ruleId"]: item["target"]["params"]
        for item in inbox.Table(RIDERS).scan()["Items"]
    }
    assert params["PAYMENT_SUCCEEDED"] == {"tourId": TOUR, "orderId": order_id}
    # One reminder goes to many riders, so it names no order.
    assert params["PAYMENT_DUE_REMINDER"] == {"tourId": TOUR}


# ----------------------------------------------------------------------------
# Exceptions
# ----------------------------------------------------------------------------


def test_a_case_of_a_payment_is_announced(inbox):
    order_id = _new_order()
    _apply(inbox, order_id, "FAILED")
    retry(order_id)
    _apply(inbox, order_id)

    # The first attempt succeeds after all: a duplicate.
    _apply(inbox, order_id, index=0, providerTxnRef="txn-2", utr="412345678902")

    assert _sent(inbox, STAFF) == [("PAYMENT_EXCEPTION_RAISED", ADMINS)]
    (case,) = inbox.Table(STAFF).scan()["Items"]
    assert case["body"] == f"New DUPLICATE_PAYMENT case (Tour {TOUR})."
    assert case["tourId"] == TOUR


def test_a_case_without_a_tour_is_announced_once(inbox):
    for _ in range(2):
        exceptions.raise_exception(exceptions.SETTLEMENT_UNKNOWN, None, None, "stl#ref")

    (case,) = inbox.Table(STAFF).scan()["Items"]
    assert case["body"] == "New SETTLEMENT_UNKNOWN case (no tour)."


def test_a_failed_refund_has_one_alert_only(inbox):
    operation = exceptions.exception_op(
        exceptions.REFUND_FAILED, TOUR, "ord_1", "rfd_1"
    )

    exceptions.announce([operation])

    assert not _sent(inbox, STAFF)


@pytest.mark.parametrize(
    "status, kind, expected",
    [
        ("REVERSED", "REVERSAL", "PAYMENT_REVERSED"),
        ("OPEN", "DISPUTE", "PAYMENT_EXCEPTION_RAISED"),
    ],
)
def test_a_reversal_or_dispute_has_one_alert(inbox, status, kind, expected):
    order_id = _new_order()
    _apply(inbox, order_id)

    _reversal(inbox, order_id, status, kind)

    assert _sent(inbox, STAFF) == [(expected, ADMINS)]


# ----------------------------------------------------------------------------
# Due reminders
# ----------------------------------------------------------------------------


def test_riders_who_can_pay_an_activity_are_reminded(inbox):
    status, data = _remind(_activity())

    assert (status, data) == (200, {"recipients": 2, "truncated": False})
    assert sorted(_sent(inbox)) == [
        ("PAYMENT_DUE_REMINDER", "PROFILE#PB"),
        ("PAYMENT_DUE_REMINDER", "PROFILE#PC"),
    ]


def test_paid_and_paying_riders_are_not_reminded(inbox):
    _new_order()  # R1 has a payment in progress.
    assert offline(_activity_body("R2"))[0] == 201

    assert _remind(_activity())[1]["recipients"] == 0
    assert "PAYMENT_DUE_REMINDER" not in _rules(inbox)


def test_only_eligible_applicants_are_reminded(inbox):
    assert _remind(_activity(JOIN, "ACT-003"))[1]["recipients"] == 1
    _applicant_status(inbox, "PRE_REGISTERED")

    assert _remind(_activity(JOIN, "ACT-003"))[1]["recipients"] == 0


@pytest.mark.parametrize(
    "changes", [{"status": "COMPLETED"}, {"endDate": "2026-03-02"}]
)
def test_nobody_is_reminded_when_the_activity_cannot_be_paid(inbox, changes):
    table = inbox.Table(f"test-stack-EventOccurrence-{TOUR}")
    occurrence = table.get_item(Key={"eventId": GALA, "dateSeq": "2026-03-01#1"})
    table.put_item(Item={**occurrence["Item"], **changes})

    assert _remind(_activity())[1]["recipients"] == 0


def test_orders_named_are_reminded_while_they_can_be_paid(inbox):
    (open_id,) = _request(("APPLICANT", "P1"), title="Jersey")
    (cancelled_id,) = _request(("TOUR_RIDER", "R2"), title="Jersey")
    (expired_id,) = _request(("TOUR_RIDER", "R2"), title="Cap")
    cancel(cancelled_id)
    _set(inbox, expired_id, "ORDER", expiresAt="2020-01-01T00:00:00Z")
    # A failed activity payment leaves its order open.
    activity_id = _new_order()
    _apply(inbox, activity_id, "FAILED")

    status, data = _remind(
        {"orderIds": [open_id, cancelled_id, expired_id, activity_id]}
    )

    assert (status, data["recipients"]) == (200, 2)
    reminded = [a for rule, a in _sent(inbox) if rule == "PAYMENT_DUE_REMINDER"]
    assert sorted(reminded) == ["PROFILE#PA", "PROFILE#PB"]
    assert _order_item(inbox, activity_id)["status"] == "OPEN"


def test_an_open_order_of_an_unpayable_activity_is_left_out(inbox):
    order_id = _new_order()
    _apply(inbox, order_id, "FAILED")
    table = inbox.Table(f"test-stack-EventOccurrence-{TOUR}")
    occurrence = table.get_item(Key={"eventId": GALA, "dateSeq": "2026-03-01#1"})
    table.put_item(Item={**occurrence["Item"], "status": "CANCELLED"})

    assert _remind({"orderIds": [order_id]})[1]["recipients"] == 0


def test_recipients_are_capped(inbox, monkeypatch):
    monkeypatch.setattr(reminders, "MAX_RECIPIENTS", 1)

    assert _remind(_activity())[1] == {"recipients": 1, "truncated": True}
    assert _sent(inbox) == [("PAYMENT_DUE_REMINDER", "PROFILE#PB")]


@pytest.mark.parametrize(
    "body, expected",
    [
        ({}, (400, "VALIDATION_ERROR")),
        ({"orderIds": []}, (400, "VALIDATION_ERROR")),
        ({"orderIds": ["a b"]}, (400, "VALIDATION_ERROR")),
        ({"eventId": GALA}, (400, "VALIDATION_ERROR")),
        ({**_body()}, (400, "VALIDATION_ERROR")),
        ({"orderIds": ["ord_none"]}, (404, "PAYMENT_ORDER_NOT_FOUND")),
        (_activity("EVT-NONE"), (404, "EVENT_NOT_FOUND")),
        (_activity(GALA, "ACT-002"), (409, "PAYMENT_NOT_REQUIRED")),
    ],
)
def test_reminder_validation(inbox, body, expected):
    assert _remind(body) == expected
    assert not _sent(inbox)


def test_reminders_need_permission_and_payments(inbox):
    assert _remind(_activity(), groups="SUPER_USER")[0] == 403
    _tour(inbox, paymentsEnabled=False)

    assert _remind(_activity()) == (409, "PAYMENTS_DISABLED")


def test_a_broken_notification_never_fails_a_request(inbox, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no notifications")

    monkeypatch.setattr(notify, "notify", broken)

    assert request_payment()[0] == 201
