"""Rider payment orders and attempts: order rules, attempt states, listing and ownership."""

import importlib.util
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

import dynamodb_utils
import event_engine
import tour_provisioning
from foundation import orders, settings
from foundation.models import OrderPurpose, PaymentOrder
from gateway.mock import adapter as mock_adapter
from gateway.mock import state
from integration.errors import ProviderNotConfigured

FUNCTIONS = Path(__file__).resolve().parents[1] / "src" / "functions" / "payments"
TOUR = "TOT-2027"
TODAY = "2026-03-10"
STAMP = f"{TODAY}T09:00:00Z"
GALA = "EVT-GALA"
JOIN = "EVT-JOIN"
TOUR_TABLES = (
    "Event",
    "EventOccurrence",
    "EventActivityLogs",
    "EventRegistration",
    "TourRider",
    "TourApplicant",
    "Payment",
)


def _handler(name):
    spec = importlib.util.spec_from_file_location(name, FUNCTIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.lambda_handler


CREATE = _handler("create_payment_order")
ATTEMPT = _handler("create_payment_attempt")
GET = _handler("get_my_payment_order")
TOUR_LIST = _handler("list_my_tour_payments")
ALL_LIST = _handler("list_my_payments")


def _call(handler, sub, path=None, body=None, key=None, query=None, groups="RIDER"):
    headers = {"idempotency-key": key} if key else {}
    response = handler(
        {
            "version": "2.0",
            "requestContext": {
                "authorizer": {
                    "jwt": {"claims": {"sub": sub, "cognito:groups": groups}}
                }
            },
            "pathParameters": path,
            "queryStringParameters": query,
            "headers": headers,
            "body": json.dumps(body) if body is not None else None,
        },
        None,
    )
    payload = json.loads(response["body"])
    result = payload["data"] if payload["success"] else payload["error"]["code"]
    return response["statusCode"], result


def _key():
    return str(uuid.uuid4())


def _body(event_id=GALA, activity_id="ACT-001"):
    return {
        "eventId": event_id,
        "occurrenceId": f"{event_id}#2026-03-01#1",
        "activityId": activity_id,
    }


def create(sub="sub-b", body=None, key=None, tour=TOUR):
    return _call(CREATE, sub, {"tourId": tour}, body or _body(), key or _key())


def retry(order_id, sub="sub-b", key=None):
    path = {"tourId": TOUR, "orderId": order_id}
    return _call(ATTEMPT, sub, path, key=key or _key())


def get(order_id, sub="sub-b"):
    return _call(GET, sub, {"tourId": TOUR, "orderId": order_id})


def _reconciliation_table(dynamodb):
    keys = ("pk", "sk", "gsi1pk", "gsi1sk")
    dynamodb.create_table(
        TableName="o-reconciliation",
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in keys],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "TypeStatusIndex",
                "KeySchema": [
                    {"AttributeName": "gsi1pk", "KeyType": "HASH"},
                    {"AttributeName": "gsi1sk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _table(dynamodb, name, hash_key, range_key=None, index=False):
    keys = [(hash_key, "HASH")] + ([(range_key, "RANGE")] if range_key else [])
    attributes = [key for key, _ in keys]
    extra = {}
    if index:
        attributes += ["pendingShard", "nextCheckAt"]
        extra["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "PendingIndex",
                "KeySchema": [
                    {"AttributeName": "pendingShard", "KeyType": "HASH"},
                    {"AttributeName": "nextCheckAt", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ]
    dynamodb.create_table(
        TableName=name,
        KeySchema=[{"AttributeName": k, "KeyType": t} for k, t in keys],
        AttributeDefinitions=[
            {"AttributeName": k, "AttributeType": "S"} for k in attributes
        ],
        BillingMode="PAY_PER_REQUEST",
        **extra,
    )


def _activity(activity_id, payment=True, **extra):
    activity = {
        "activityId": activity_id,
        "name": "Activity",
        "sequenceNo": int(activity_id[-1]),
        "selfServiceAllowed": True,
        **extra,
    }
    if payment:
        activity["payment"] = {
            "enabled": True,
            "amountPaise": 150000,
            "description": "Gala dinner",
        }
    return activity


def _event_items(dynamodb, tour_id):
    for event_id, scope, activities in (
        (GALA, "TOUR_RIDER", [_activity("ACT-001"), _activity("ACT-002", False)]),
        (JOIN, "APPLICANT", [_activity("ACT-003", eligibleStatuses=["CONFIRMED"])]),
    ):
        dynamodb.Table(f"test-stack-Event-{tour_id}").put_item(
            Item={
                "eventId": event_id,
                "eventName": event_id,
                "eventType": "OTHER",
                "location": "Hall",
                "participantScope": scope,
                "selfServiceAllowed": True,
                "activities": activities,
                "updatedAt": STAMP,
            }
        )
        dynamodb.Table(f"test-stack-EventOccurrence-{tour_id}").put_item(
            Item={
                "eventId": event_id,
                "dateSeq": "2026-03-01#1",
                "occurrenceId": f"{event_id}#2026-03-01#1",
                "startDate": "2026-03-01",
                "endDate": "2026-03-31",
                "status": "ACTIVE",
            }
        )


@pytest.fixture(name="world")
def _world(monkeypatch, aws_credentials):
    environment = {
        "STACK_NAME": "test-stack",
        "ENVIRONMENT": "dev",
        "PAYMENT_ALLOWED_MODES": "MOCK,SANDBOX",
        "TOUR_MASTER_TABLE": "o-tour-master",
        "APP_CONFIG_TABLE": "o-app-config",
        "RIDER_COGNITO_USER_TABLE": "o-links",
        "RIDER_TOURS_TABLE": "o-rider-tours",
        "PAYMENT_LOOKUP_TABLE": "o-lookup",
        "PAYMENT_RECONCILIATION_TABLE": "o-reconciliation",
    }
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("RIDER_USER_POOL_ID", raising=False)
    monkeypatch.setattr(event_engine, "utc_today_iso", lambda: TODAY)

    with mock_aws():
        dynamodb = boto3.resource("dynamodb")
        client = boto3.client("dynamodb")
        monkeypatch.setattr(dynamodb_utils, "TABLES", {})
        monkeypatch.setattr(dynamodb_utils, "dynamodb", dynamodb)
        _table(dynamodb, "o-tour-master", "tourId")
        _table(dynamodb, "o-app-config", "configType", "configId")
        _table(dynamodb, "o-links", "cognitoUserName")
        _table(dynamodb, "o-rider-tours", "profileId", "tourId")
        _table(dynamodb, "o-lookup", "refKey", index=True)
        _reconciliation_table(dynamodb)
        dynamodb.Table("o-app-config").put_item(
            Item={
                "configType": "PAYMENT",
                "configId": "SETTINGS",
                "config": {"enabled": True, "mode": "MOCK"},
            }
        )
        for tour_id in (TOUR, "TOT-2028"):
            for table_type in TOUR_TABLES:
                tour_provisioning.create_tour_table(client, table_type, tour_id)
            dynamodb.Table("o-tour-master").put_item(
                Item={
                    "tourId": tour_id,
                    "name": f"Tour {tour_id}",
                    "status": "OPEN",
                    "provisionedAt": STAMP,
                    "paymentsEnabled": True,
                }
            )
            _event_items(dynamodb, tour_id)
            for sub, profile_id, rider_id in (("b", "PB", "R1"), ("c", "PC", "R2")):
                dynamodb.Table(f"test-stack-TourRider-{tour_id}").put_item(
                    Item={
                        "riderId": rider_id,
                        "profileId": profile_id,
                        "status": "REGISTERED",
                    }
                )
                dynamodb.Table("o-rider-tours").put_item(
                    Item={"profileId": profile_id, "tourId": tour_id}
                )
                dynamodb.Table("o-links").put_item(
                    Item={"cognitoUserName": f"sub-{sub}", "profileId": profile_id}
                )
        dynamodb.Table("o-links").put_item(
            Item={"cognitoUserName": "sub-a", "profileId": "PA"}
        )
        dynamodb.Table(f"test-stack-TourApplicant-{TOUR}").put_item(
            Item={"preRegistrationId": "P1", "profileId": "PA", "status": "CONFIRMED"}
        )
        settings.clear_cache()
        yield dynamodb
        settings.clear_cache()


def _items(world, order_id, tour=TOUR):
    table = world.Table(f"test-stack-Payment-{tour}")
    condition = Key("orderId").eq(order_id)
    return table.query(KeyConditionExpression=condition)["Items"]


def _of(items, prefix):
    return [item for item in items if item["sk"].startswith(prefix)]


def _lookup(world, prefix):
    found = world.Table("o-lookup").scan()["Items"]
    return [item for item in found if item["refKey"].startswith(prefix)]


def _provider(world, order_id, **changes):
    """Change what the mock provider says about the order's latest attempt."""
    ref = _of(_items(world, order_id), "ATTEMPT#")[-1]["providerOrderRef"]
    record = state.load(state.PAYMENT_PREFIX + ref)
    state.save(state.PAYMENT_PREFIX + ref, {**record, **changes})


def _set(world, order_id, sk, **changes):
    item = next(i for i in _items(world, order_id) if i["sk"] == sk)
    world.Table(f"test-stack-Payment-{TOUR}").put_item(Item={**item, **changes})


def _last_attempt(world, order_id):
    return _of(_items(world, order_id), "ATTEMPT#")[-1]


def _definition(world, event_id=GALA):
    table = world.Table(f"test-stack-Event-{TOUR}")
    return table.get_item(Key={"eventId": event_id})["Item"]


# ----------------------------------------------------------------------------
# Creating an order
# ----------------------------------------------------------------------------


def test_new_order_starts_a_pending_mock_attempt(world):
    status, data = create()

    assert status == 201
    order, session = data["order"], data["session"]
    assert order["status"] == order["displayStatus"] == "IN_PROGRESS"
    assert (order["participantType"], order["participantId"]) == ("TOUR_RIDER", "R1")
    assert (order["amountPaise"], order["title"]) == (150000, "Gala dinner")
    assert order["activityKey"] == f"{GALA}#2026-03-01#1#ACT-001"
    assert "profileId" not in order and "createdBy" not in order
    assert order["latestAttempt"]["status"] == "PENDING"
    assert session["attemptId"] == order["latestAttempt"]["attemptId"]
    assert session["payload"]["amountPaise"] == 150000
    assert (session["provider"], session["mode"]) == ("mock", "MOCK")

    items = _items(world, order["orderId"])
    assert [event["type"] for event in _of(items, "EVT#")] == [
        "ORDER_CREATED",
        "ATTEMPT_CREATED",
        "ATTEMPT_PENDING",
    ]
    (reference,) = _lookup(world, "PORDER#mock#")
    assert reference["orderId"] == order["orderId"] and reference["expiresAt"]
    (watch,) = _lookup(world, "WATCH#ATTEMPT#")
    assert watch["pendingShard"] == "WATCH" and watch["nextCheckAt"]


def test_applicant_pays_under_the_pre_registration_id(world):
    status, data = create("sub-a", _body(JOIN, "ACT-003"))

    assert status == 201
    assert data["order"]["participantType"] == "APPLICANT"
    assert data["order"]["participantId"] == "P1"


def test_the_first_order_locks_the_activity_once(world):
    assert create()[0] == 201
    locked = _definition(world)
    assert create("sub-c")[0] == 201

    assert locked["paymentLockedAt"]
    assert _definition(world)["paymentLockedActivityIds"] == ["ACT-001"]
    assert _definition(world)["paymentLockedAt"] == locked["paymentLockedAt"]
    assert _definition(world)["updatedAt"] == STAMP


def test_an_event_changed_under_the_order_is_read_again(world, monkeypatch):
    real = orders._new_order  # pylint: disable=protected-access
    calls = []

    def changed_first(*args):
        if not calls:
            definition = _definition(world)
            definition["activities"][0]["payment"]["amountPaise"] = 175000
            definition["updatedAt"] = f"{TODAY}T10:00:00Z"
            world.Table(f"test-stack-Event-{TOUR}").put_item(Item=definition)
        calls.append(1)
        return real(*args)

    monkeypatch.setattr(orders, "_new_order", changed_first)

    status, data = create()

    assert status == 201 and len(calls) == 2
    assert data["order"]["amountPaise"] == 175000


@pytest.mark.parametrize(
    "config, tour_changes",
    [
        ({"enabled": False, "mode": "MOCK"}, {}),
        ({"enabled": True, "mode": "MOCK"}, {"paymentsEnabled": False}),
        ({"enabled": True, "mode": "MOCK"}, {"status": "ARCHIVED"}),
    ],
)
def test_switch_off_rejects_new_payments(world, config, tour_changes):
    world.Table("o-app-config").put_item(
        Item={"configType": "PAYMENT", "configId": "SETTINGS", "config": config}
    )
    tour = world.Table("o-tour-master").get_item(Key={"tourId": TOUR})["Item"]
    world.Table("o-tour-master").put_item(Item={**tour, **tour_changes})

    assert create() == (409, "PAYMENTS_DISABLED")


@pytest.mark.parametrize(
    "sub, body, expected",
    [
        ("sub-b", _body(GALA, "ACT-002"), (409, "PAYMENT_NOT_REQUIRED")),
        ("sub-b", _body(GALA, "ACT-009"), (404, "ACTIVITY_NOT_FOUND")),
        ("sub-b", _body("EVT-NONE"), (404, "EVENT_NOT_FOUND")),
        (
            "sub-b",
            {**_body(), "occurrenceId": f"{JOIN}#2026-03-01#1"},
            (404, "OCCURRENCE_NOT_FOUND"),
        ),
        ("sub-b", {**_body(), "amountPaise": 1}, (400, "VALIDATION_ERROR")),
        ("sub-a", _body(), (403, "RIDER_NOT_IN_TOUR")),
        ("sub-b", _body(JOIN, "ACT-003"), (404, "APPLICATION_NOT_FOUND")),
        ("sub-x", _body(), (403, "RIDER_NOT_IN_TOUR")),
    ],
)
def test_rejected_requests_write_nothing(world, sub, body, expected):
    assert create(sub, body) == expected
    assert world.Table(f"test-stack-Payment-{TOUR}").scan()["Items"] == []


def test_event_engine_errors_are_passed_through(world, monkeypatch):
    monkeypatch.setattr(event_engine, "utc_today_iso", lambda: "2026-05-01")
    assert create() == (409, "ACTIVITY_WINDOW_CLOSED")

    monkeypatch.setattr(event_engine, "utc_today_iso", lambda: TODAY)
    world.Table(f"test-stack-TourApplicant-{TOUR}").put_item(
        Item={"preRegistrationId": "P1", "profileId": "PA", "status": "PRE_REGISTERED"}
    )
    assert create("sub-a", _body(JOIN, "ACT-003")) == (
        403,
        "PARTICIPANT_STATUS_NOT_ELIGIBLE",
    )


def test_management_groups_cannot_pay(world):
    status, code = _call(
        CREATE,
        "sub-b",
        {"tourId": TOUR},
        _body(),
        _key(),
        groups="ADMINISTRATOR",
    )
    assert (status, code) == (403, "FORBIDDEN")


def test_without_a_usable_provider_nothing_is_written(world):
    world.Table("o-app-config").put_item(
        Item={
            "configType": "PAYMENT",
            "configId": "SETTINGS",
            "config": {"enabled": True, "mode": "SANDBOX"},
        }
    )

    assert create() == (503, "PAYMENT_PROVIDER_NOT_CONFIGURED")
    assert world.Table(f"test-stack-Payment-{TOUR}").scan()["Items"] == []


# ----------------------------------------------------------------------------
# Idempotency and rate limit
# ----------------------------------------------------------------------------


def test_a_repeated_key_returns_the_first_result(world):
    key = _key()
    first = create(key=key)

    assert create(key=key) == first
    assert len(_of(_items(world, first[1]["order"]["orderId"]), "ATTEMPT#")) == 1


def test_a_key_cannot_be_reused_for_another_request(world):
    key = _key()
    create(key=key)

    assert create(body=_body(GALA, "ACT-002"), key=key) == (
        422,
        "IDEMPOTENCY_KEY_REUSED",
    )
    # Keys belong to their caller.
    assert create("sub-c", key=key)[0] == 201


@pytest.mark.parametrize("key", [None, "not-a-uuid"])
def test_a_key_is_required(world, key):
    status = _call(CREATE, "sub-b", {"tourId": TOUR}, _body(), key)

    assert status == (400, "IDEMPOTENCY_KEY_REQUIRED")


def test_a_failed_request_releases_its_key(world):
    key = _key()
    assert create(body=_body(GALA, "ACT-002"), key=key)[0] == 409

    assert create(body=_body(GALA, "ACT-002"), key=key) == (409, "PAYMENT_NOT_REQUIRED")
    assert _lookup(world, "IDEM#") == []


def test_creations_are_rate_limited_per_rider(world):
    world.Table("o-app-config").put_item(
        Item={
            "configType": "PAYMENT",
            "configId": "SETTINGS",
            "config": {
                "enabled": True,
                "mode": "MOCK",
                "riderRateLimit": {"count": 2, "windowMinutes": 60},
            },
        }
    )
    key = _key()

    assert [create(key=key)[0], create()[0]] == [201, 200]
    assert create() == (429, "PAYMENT_RATE_LIMITED")
    assert create(key=key)[0] == 201  # a replay is not counted
    assert create("sub-c")[0] == 201


# ----------------------------------------------------------------------------
# The attempt in progress
# ----------------------------------------------------------------------------


def test_a_pending_attempt_is_handed_out_again(world):
    _, first = create()
    status, again = create()

    assert status == 200
    assert again["order"]["orderId"] == first["order"]["orderId"]
    assert again["session"] == first["session"]
    assert retry(first["order"]["orderId"]) == (200, again)


@pytest.mark.parametrize("gateway_status", ["FAILED", "EXPIRED"])
def test_an_attempt_the_provider_ended_is_replaced(world, gateway_status):
    _, first = create()
    order_id = first["order"]["orderId"]
    _provider(world, order_id, status=gateway_status, failureCode="DECLINED")

    status, data = retry(order_id)

    assert status == 201
    assert data["session"]["attemptId"] != first["session"]["attemptId"]
    old, new = _of(_items(world, order_id), "ATTEMPT#")
    assert (old["attemptStatus"], old["failureCode"]) == (gateway_status, "DECLINED")
    assert new["attemptStatus"] == "PENDING"
    (watch,) = _lookup(world, "WATCH#")
    assert watch["attemptId"] == new["attemptId"]


def test_an_expired_session_is_replaced_and_still_watched(world):
    _, first = create()
    order_id = first["order"]["orderId"]
    attempt = _last_attempt(world, order_id)
    _set(world, order_id, attempt["sk"], expiresAt="2026-01-01T00:00:00Z")

    status, data = create()

    assert status == 201 and data["order"]["orderId"] == order_id
    old = _of(_items(world, order_id), "ATTEMPT#")[0]
    assert (old["attemptStatus"], old["failureCode"]) == ("EXPIRED", "TIMEOUT")
    assert len(_lookup(world, "WATCH#")) == 2


@pytest.mark.parametrize(
    "gateway_status, attempt_status", [("PENDING", "UNKNOWN"), ("FAILED", "FAILED")]
)
def test_an_unknown_attempt_only_becomes_failed(world, gateway_status, attempt_status):
    _, first = create()
    order_id = first["order"]["orderId"]
    attempt = _last_attempt(world, order_id)
    _set(world, order_id, attempt["sk"], attemptStatus="UNKNOWN")
    _provider(world, order_id, status=gateway_status)

    assert retry(order_id)[0] == 201
    assert _of(_items(world, order_id), "ATTEMPT#")[0]["attemptStatus"] == (
        attempt_status
    )


def test_a_payment_that_went_through_is_never_paid_again(world):
    _, first = create()
    order_id = first["order"]["orderId"]
    _provider(world, order_id, status="SUCCESS", succeedsAt=STAMP)

    # The callback is still missing, so the order is completed here.
    assert create() == (409, "ALREADY_PAID")
    assert retry(order_id) == (409, "ALREADY_PAID")
    assert get(order_id)[1]["order"]["status"] == "PAID"
    assert len(_of(_items(world, order_id), "ATTEMPT#")) == 1


def test_a_success_that_cannot_be_applied_is_not_paid_again(world):
    _, first = create()
    order_id = first["order"]["orderId"]
    _provider(world, order_id, status="SUCCESS", succeedsAt=STAMP, amountPaise=1)

    assert create() == (409, "PAYMENT_STATE_CHANGED")
    assert len(_of(_items(world, order_id), "ATTEMPT#")) == 1


def test_an_unreachable_provider_stops_the_retry(world, monkeypatch):
    _, first = create()

    def broken(_self, _ref):
        raise TimeoutError

    monkeypatch.setattr(mock_adapter.Adapter, "query_payment", broken)

    assert retry(first["order"]["orderId"]) == (502, "PAYMENT_GATEWAY_ERROR")
    assert len(_of(_items(world, first["order"]["orderId"]), "ATTEMPT#")) == 1


@pytest.mark.parametrize(
    "error, expected",
    [
        (TimeoutError(), (502, "PAYMENT_GATEWAY_ERROR")),
        (ProviderNotConfigured(), (503, "PAYMENT_PROVIDER_NOT_CONFIGURED")),
    ],
)
def test_a_session_failure_reopens_the_order(world, monkeypatch, error, expected):
    real = mock_adapter.Adapter.create_session

    def broken(*_args):
        raise error

    monkeypatch.setattr(mock_adapter.Adapter, "create_session", broken)
    key = _key()

    assert create(key=key) == expected
    (order,) = [
        item
        for item in world.Table(f"test-stack-Payment-{TOUR}").scan()["Items"]
        if item["sk"] == "ORDER"
    ]
    assert order["status"] == "OPEN"
    attempt = _last_attempt(world, order["orderId"])
    assert (attempt["attemptStatus"], attempt["failureCode"]) == (
        "FAILED",
        "GATEWAY_ERROR",
    )
    assert _lookup(world, "WATCH#") == []

    monkeypatch.setattr(mock_adapter.Adapter, "create_session", real)
    status, data = create(key=key)
    assert status == 201 and data["order"]["orderId"] == order["orderId"]


def test_an_abandoned_session_request_is_recovered(world):
    _, first = create()
    order_id = first["order"]["orderId"]
    attempt = _last_attempt(world, order_id)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _set(world, order_id, attempt["sk"], attemptStatus="INITIATED", createdAt=now)

    # Another request may still be creating the session.
    assert retry(order_id) == (409, "PAYMENT_STATE_CHANGED")

    _set(world, order_id, attempt["sk"], createdAt="2026-01-01T00:00:00Z")
    assert retry(order_id)[0] == 201
    assert _of(_items(world, order_id), "ATTEMPT#")[0]["attemptStatus"] == "FAILED"


# ----------------------------------------------------------------------------
# Order states, requests and ownership
# ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "order_status, expected",
    [
        ("PAID", "ALREADY_PAID"),
        ("REVERSED", "ORDER_NOT_PAYABLE"),
        ("CANCELLED", "ORDER_NOT_PAYABLE"),
    ],
)
def test_a_finished_order_cannot_be_paid(world, order_status, expected):
    _, first = create()
    order_id = first["order"]["orderId"]
    _set(world, order_id, "ORDER", status=order_status)
    # A paid order has its record, which must not turn the answer into a duplicate.
    world.Table(f"test-stack-EventActivityLogs-{TOUR}").put_item(
        Item={
            "occurrenceId": f"{GALA}#2026-03-01#1",
            "recordId": "R1#ACT-001",
            "riderId": "R1",
            "activityId": "ACT-001",
        }
    )

    assert create() == (409, expected)
    assert retry(order_id) == (409, expected)


def _request_order(world, order_id="ord_REQ1", **changes):
    order = PaymentOrder(
        orderId=order_id,
        tourId=TOUR,
        purpose=OrderPurpose.REQUEST,
        participantType="TOUR_RIDER",
        participantId="R1",
        profileId="PB",
        title="Jersey",
        amountPaise=80000,
        **changes,
    ).to_item()
    world.Table(f"test-stack-Payment-{TOUR}").put_item(Item=order)
    return order_id


def test_a_request_is_paid_through_an_attempt(world):
    order_id = _request_order(world, expiresAt="2099-01-01T00:00:00Z")

    status, data = retry(order_id)

    assert status == 201
    assert data["order"]["status"] == "IN_PROGRESS"
    assert data["order"]["eventId"] is None and data["order"]["activityKey"] is None
    assert data["session"]["payload"]["amountPaise"] == 80000


def test_an_expired_request_cannot_be_paid(world):
    order_id = _request_order(world, expiresAt="2026-01-01T00:00:00Z")

    assert retry(order_id) == (409, "ORDER_NOT_PAYABLE")


def test_a_session_ends_with_its_request(world):
    soon = datetime.now(timezone.utc).strftime("%Y-%m-%dT23:59:59Z")
    order_id = _request_order(world, expiresAt=soon)

    assert retry(order_id)[1]["session"]["expiresAt"] <= soon


def test_another_riders_order_is_not_found(world):
    order_id = create()[1]["order"]["orderId"]

    for caller in ("sub-c", "sub-a"):
        assert get(order_id, caller) == (404, "PAYMENT_ORDER_NOT_FOUND")
        assert retry(order_id, caller) == (404, "PAYMENT_ORDER_NOT_FOUND")
    assert get("ord_NONE") == (404, "PAYMENT_ORDER_NOT_FOUND")
    assert get(order_id)[1]["order"]["orderId"] == order_id


def test_refunds_change_the_display_status(world):
    order_id = _request_order(world, paidPaise=80000, refundedPaise=30000)
    _set(world, order_id, "ORDER", status="PAID")
    world.Table(f"test-stack-Payment-{TOUR}").put_item(
        Item={
            "orderId": order_id,
            "sk": "REFUND#rfd_1",
            "refundId": "rfd_1",
            "amountPaise": 30000,
            "refundStatus": "SUCCESS",
            "mode": "GATEWAY",
            "reason": "internal",
            "requestedBy": "staff",
        }
    )

    order = get(order_id)[1]["order"]

    assert order["displayStatus"] == "PARTLY_REFUNDED"
    assert order["refunds"][0]["status"] == "SUCCESS"
    assert "reason" not in order["refunds"][0]


def test_tour_payments_cover_both_participant_ids(world):
    mine = create()[1]["order"]["orderId"]
    # The same person's earlier order as an applicant.
    world.Table(f"test-stack-TourApplicant-{TOUR}").put_item(
        Item={"preRegistrationId": "P2", "profileId": "PB", "status": "REGISTERED"}
    )
    _request_order(world, "ord_APP", createdAt="2026-01-01T00:00:00Z")
    _set(world, "ord_APP", "ORDER", participantId="P2")
    create("sub-c")

    status, data = _call(TOUR_LIST, "sub-b", {"tourId": TOUR})

    assert status == 200
    assert [order["orderId"] for order in data["orders"]] == [mine, "ord_APP"]


def test_my_payments_pages_across_tours(world):
    first = create()[1]["order"]["orderId"]
    second = create(tour="TOT-2028")[1]["order"]["orderId"]
    _set(world, first, "ORDER", createdAt="2026-01-01T00:00:00Z")
    # An archived tour has no tables any more.
    world.Table("o-rider-tours").put_item(
        Item={"profileId": "PB", "tourId": "TOT-2019"}
    )

    status, page = _call(ALL_LIST, "sub-b", query={"limit": "1"})
    assert status == 200
    assert [(o["orderId"], o["tourName"]) for o in page["orders"]] == [
        (second, "Tour TOT-2028")
    ]

    _, rest = _call(
        ALL_LIST, "sub-b", query={"limit": "1", "nextToken": page["nextToken"]}
    )
    assert [o["orderId"] for o in rest["orders"]] == [first]
    assert rest["nextToken"] is None


@pytest.mark.parametrize(
    "query", [{"limit": "0"}, {"limit": "101"}, {"nextToken": "nonsense"}]
)
def test_my_payments_rejects_bad_paging(world, query):
    assert _call(ALL_LIST, "sub-b", query=query) == (400, "VALIDATION_ERROR")
