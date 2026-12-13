"""Mock payment gateway: adapter, scenarios, settlements, callbacks and the simulate API."""

import importlib
import importlib.util
import json
import sys
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

import dynamodb_utils
from foundation.defaults import SETTINGS_DEFAULTS
from gateway.mock import adapter as mock_adapter
from gateway.mock import config, scenarios, simulate, state, wire
from integration import callbacks, registry, secrets
from integration.errors import InvalidSignature, PaymentError, ProviderNotConfigured
from integration.models import (
    FailureCode,
    GatewayPaymentStatus,
    GatewayRefundStatus,
    GatewayReversalEvent,
    SettlementLineType,
)

HANDLER = (
    Path(__file__).resolve().parents[1] / "src" / "functions" / "payments"
) / "mock_simulate.py"
LOOKUP = "mock-test-lookup"
APP_CONFIG = "mock-test-app-config"
LINKS = "mock-test-links"
CALLBACK_BASE = "https://callback.example.test/dev"
# 2026-12-13 20:00 UTC is already 14 December in India.
NOW = datetime(2026, 12, 13, 20, 0, tzinfo=timezone.utc)
ATTEMPT = {"attemptId": "att_A1", "amountPaise": 2500000}
REF = "mock_ord_A1"


class Clock:
    """Stands in for ``state.now_utc``."""

    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)


def _table(name, hash_key, range_key=None, index=False):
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
    return boto3.resource("dynamodb").create_table(
        TableName=name,
        KeySchema=[{"AttributeName": k, "KeyType": t} for k, t in keys],
        AttributeDefinitions=[
            {"AttributeName": k, "AttributeType": "S"} for k in attributes
        ],
        BillingMode="PAY_PER_REQUEST",
        **extra,
    )


@pytest.fixture(name="clock")
def _clock(monkeypatch, aws_credentials):
    for name, value in {
        "PAYMENT_LOOKUP_TABLE": LOOKUP,
        "APP_CONFIG_TABLE": APP_CONFIG,
        "RIDER_COGNITO_USER_TABLE": LINKS,
        "STACK_NAME": "dev",
        "ENVIRONMENT": "dev",
        "PAYMENT_ALLOWED_MODES": "MOCK,SANDBOX",
        "PAYMENT_CALLBACK_BASE_URL": CALLBACK_BASE,
    }.items():
        monkeypatch.setenv(name, value)
    clock = Clock()
    monkeypatch.setattr(state, "now_utc", clock)
    with mock_aws():
        monkeypatch.setattr(dynamodb_utils, "TABLES", {})
        monkeypatch.setattr(secrets, "_clients", {})
        secrets.clear_cache()
        _table(LOOKUP, "refKey", index=True)
        _table(APP_CONFIG, "configType", "configId")
        _table(LINKS, "cognitoUserName")
        _table("dev-Payment-TOT-2027", "orderId", "sk")
        _put_secret("callback-secret", "current-secret")
        yield clock
        secrets.clear_cache()


@pytest.fixture(name="sent")
def _sent(monkeypatch):
    """Callbacks the simulator posts, as (url, headers, body)."""
    requests = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def urlopen(request, timeout):
        assert timeout
        requests.append((request.full_url, dict(request.header_items()), request.data))
        return Response()

    monkeypatch.setattr(simulate.urllib.request, "urlopen", urlopen)
    return requests


def _put_secret(name, value):
    boto3.client("ssm").put_parameter(
        Name=f"/dev/payments/mock/{name}",
        Value=value,
        Type="SecureString",
        Overwrite=True,
    )


def _adapter():
    return mock_adapter.Adapter()


def _session(attempt=None, merchant=None):
    return _adapter().create_session({}, attempt or ATTEMPT, merchant or {})


def _events(sent):
    """Parse the posted callbacks the way the callback API will."""
    return [
        event
        for _, headers, body in sent
        for event in callbacks.verify_and_parse("mock", headers, body)
    ]


@pytest.fixture(name="real_time")
def _real_time(monkeypatch):
    """Sign and verify at the same instant."""
    monkeypatch.setattr(callbacks.time, "time", lambda: 1_796_464_931)


# ---------------------------------------------------------------------------
# Sessions, queries and configuration
# ---------------------------------------------------------------------------


def test_registry_loads_the_mock_adapter(clock):
    assert isinstance(registry.adapter_for_mode("MOCK"), mock_adapter.Adapter)
    assert _adapter().credential_names() == ["callback-secret"]


def test_session_describes_a_pending_payment(clock):
    session = _session(merchant={"displayName": "TN Cycling", "payeeVpa": "tnc@okbank"})
    assert (session.provider, session.mode) == ("mock", "MOCK")
    assert session.providerOrderRef == REF
    assert session.expiresAt == "2026-12-13T20:15:00Z"
    assert session.payload == {
        "mockSessionId": "mock_ses_A1",
        "providerOrderRef": REF,
        "amountPaise": 2500000,
        "payeeName": "TN Cycling",
        "upiIntentUri": "upi://pay?pa=tnc@okbank&am=25000.00&cu=INR",
    }
    event = _adapter().query_payment(REF)
    assert event.status == GatewayPaymentStatus.PENDING
    assert event.utr is None


def test_session_uses_placeholder_payee_and_the_attempts_expiry(clock):
    attempt = {**ATTEMPT, "expiresAt": "2026-12-13T21:00:00Z"}
    session = _session(attempt)
    assert session.expiresAt == "2026-12-13T21:00:00Z"
    assert session.payload["payeeName"] == "Cycling Tour (Mock)"


def test_unknown_reference_is_a_gateway_error(clock):
    for query in (_adapter().query_payment, _adapter().query_refund):
        with pytest.raises(PaymentError) as raised:
            query("mock_missing")
        assert raised.value.code == "PAYMENT_GATEWAY_ERROR"


def test_defaults_match_foundation(clock):
    assert config.MOCK_DEFAULTS == SETTINGS_DEFAULTS["mock"]
    assert config.SESSION_TTL_MINUTES == SETTINGS_DEFAULTS["sessionTtlMinutes"]


def test_package_refuses_to_load_in_prod(monkeypatch):
    package = sys.modules["gateway.mock"]
    monkeypatch.setenv("ENVIRONMENT", "prod")
    with pytest.raises(ImportError):
        importlib.reload(package)
    monkeypatch.setenv("ENVIRONMENT", "dev")
    importlib.reload(package)


# ---------------------------------------------------------------------------
# Scenarios, callbacks and signatures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "outcome, statuses, final",
    [
        ("SUCCESS", ["SUCCESS"], "SUCCESS"),
        ("FAILURE", ["FAILED"], "FAILED"),
        ("CANCEL", ["FAILED"], "FAILED"),
        ("TIMEOUT", ["EXPIRED"], "EXPIRED"),
        ("PENDING", [], "PENDING"),
        ("DROP_CALLBACK", [], "SUCCESS"),
        ("DUPLICATE_SUCCESS", ["SUCCESS", "SUCCESS"], "SUCCESS"),
        ("LATE_SUCCESS", ["EXPIRED", "SUCCESS"], "SUCCESS"),
        ("REVERSAL", ["SUCCESS", "REVERSED"], "SUCCESS"),
        ("REFUND_FAIL", [], "PENDING"),
    ],
)
def test_outcome(clock, sent, real_time, outcome, statuses, final):
    _session()
    simulate.simulate(REF, outcome)
    events = _events(sent)
    assert [event.status.value for event in events] == statuses
    assert all(
        url == CALLBACK_BASE + "/v1/payments/callbacks/mock" for url, _, _ in sent
    )
    assert _adapter().query_payment(REF).status.value == final


def test_every_outcome_is_covered():
    marks = test_outcome.pytestmark[0].args[1]
    assert {case[0] for case in marks} == {o.value for o in scenarios.Outcome}


@pytest.mark.parametrize(
    "outcome, code",
    [
        ("FAILURE", FailureCode.DECLINED),
        ("CANCEL", FailureCode.USER_CANCELLED),
        ("TIMEOUT", FailureCode.TIMEOUT),
    ],
)
def test_unsuccessful_outcomes_carry_a_failure_code(
    clock, sent, real_time, outcome, code
):
    _session()
    simulate.simulate(REF, outcome)
    assert _events(sent)[0].failureCode == code


def test_callback_matches_the_status_query(clock, sent, real_time):
    _session()
    simulate.simulate(REF, "SUCCESS")
    (event,) = _events(sent)
    assert event == _adapter().query_payment(REF)
    assert event.providerTxnRef == "mock_txn_A1"
    assert len(event.utr) == 12 and event.utr.isdigit()


def test_repeats_are_replays_of_the_same_event(clock, sent, real_time):
    _session()
    simulate.simulate(REF, "DUPLICATE_SUCCESS")
    clock.advance(minutes=1)
    simulate.simulate(REF, "SUCCESS")
    events = _events(sent)
    assert len(events) == 3 and events[0] == events[1] == events[2]


def test_reversal_event(clock, sent, real_time):
    _session()
    simulate.simulate(REF, "REVERSAL")
    reversal = _events(sent)[1]
    assert isinstance(reversal, GatewayReversalEvent)
    assert reversal.amountPaise == 2500000
    assert reversal.providerOrderRef == REF


def test_pending_succeeds_after_the_delay(clock, sent):
    _session()
    simulate.simulate(REF, "PENDING")
    clock.advance(seconds=59)
    assert _adapter().query_payment(REF).status == GatewayPaymentStatus.PENDING
    clock.advance(seconds=1)
    assert _adapter().query_payment(REF).status == GatewayPaymentStatus.SUCCESS
    assert not sent


def test_signature_round_trip_and_rotation(clock, real_time):
    body = b'{"events": []}'
    headers = wire.signed_headers("current-secret", body)
    assert callbacks.verify_and_parse("mock", headers, body) == []
    _put_secret("callback-secret-previous", "old-secret")
    secrets.clear_cache()
    assert (
        callbacks.verify_and_parse(
            "mock", wire.signed_headers("old-secret", body), body
        )
        == []
    )
    for bad_headers, bad_body in (
        (wire.signed_headers("wrong", body), body),
        (headers, body + b" "),
        ({}, body),
    ):
        with pytest.raises(InvalidSignature):
            callbacks.verify_and_parse("mock", bad_headers, bad_body)


@pytest.mark.parametrize("base_url", ["", "http://callback.example.test"])
def test_nothing_changes_without_a_callback_url(clock, sent, monkeypatch, base_url):
    _session()
    monkeypatch.setenv("PAYMENT_CALLBACK_BASE_URL", base_url)
    with pytest.raises(ProviderNotConfigured):
        simulate.simulate(REF, "SUCCESS")
    assert _adapter().query_payment(REF).status == GatewayPaymentStatus.PENDING
    simulate.simulate(REF, "DROP_CALLBACK")  # needs no callback
    assert _adapter().query_payment(REF).status == GatewayPaymentStatus.SUCCESS


def test_undelivered_callback_is_a_gateway_error(clock, monkeypatch):
    def refuse(request, timeout):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(simulate.urllib.request, "urlopen", refuse)
    _session()
    with pytest.raises(PaymentError) as raised:
        simulate.simulate(REF, "SUCCESS")
    assert raised.value.status_code == 502


# ---------------------------------------------------------------------------
# Refunds and settlements
# ---------------------------------------------------------------------------


def _refund(amount=500000):
    return _adapter().refund(
        {"providerOrderRef": REF}, {"refundId": "rfd_R1", "amountPaise": amount}
    )


@pytest.mark.parametrize(
    "outcome, final", [("SUCCESS", "SUCCESS"), ("REFUND_FAIL", "FAILED")]
)
def test_refund_resolves_after_the_delay(clock, sent, outcome, final):
    _session()
    simulate.simulate(REF, "DROP_CALLBACK")
    if outcome == "REFUND_FAIL":
        simulate.simulate(REF, outcome)
    started = _refund()
    assert started.status == GatewayRefundStatus.PENDING
    clock.advance(seconds=60)
    done = _adapter().query_refund(started.providerRefundRef)
    assert done.status.value == final
    assert done.failureCode == (
        FailureCode.GATEWAY_ERROR if final == "FAILED" else None
    )


def test_each_refund_call_is_a_new_provider_refund(clock):
    _session()
    assert _refund().providerRefundRef != _refund().providerRefundRef


def test_settlement_maths_in_paise(clock, sent):
    _session()
    _session({"attemptId": "att_A2", "amountPaise": 100025})
    _session({"attemptId": "att_A3", "amountPaise": 999})  # stays unpaid
    for ref in (REF, "mock_ord_A2"):
        simulate.simulate(ref, "DROP_CALLBACK")
    _refund()
    clock.advance(minutes=5)

    # Both succeeded on 14 December IST, so they settle on the 15th.
    assert _adapter().fetch_settlements(date(2026, 12, 14)) == []
    (settlement,) = _adapter().fetch_settlements(date(2026, 12, 15))

    lines = {(line.type, line.grossPaise): line for line in settlement.lines}
    first = lines[(SettlementLineType.PAYMENT, 2500000)]
    assert (first.feePaise, first.taxPaise, first.netPaise) == (50000, 9000, 2441000)
    second = lines[(SettlementLineType.PAYMENT, 100025)]
    # 2000.5 and 360.18 paise, rounded half up.
    assert (second.feePaise, second.taxPaise, second.netPaise) == (2001, 360, 97664)
    refund = lines[(SettlementLineType.REFUND, -500000)]
    assert (refund.feePaise, refund.netPaise) == (0, -500000)
    assert len(settlement.lines) == 3
    assert settlement.grossPaise == 2100025
    assert (settlement.feesPaise, settlement.taxPaise) == (52001, 9360)
    assert settlement.netPaise == 2038664
    assert settlement.providerSettlementRef == "mock_stl_20261215"
    assert len(settlement.utr) == 12
    assert _adapter().fetch_settlements(date(2026, 12, 15)) == [settlement]


def test_settlement_uses_stored_fees_and_skips_unresolved(clock, sent):
    boto3.resource("dynamodb").Table(APP_CONFIG).put_item(
        Item={
            "configType": "PAYMENT",
            "configId": "SETTINGS",
            "config": {
                "mock": {"feeBps": 100, "taxBps": 0, "refundDelaySeconds": 3600}
            },
        }
    )
    _session()
    simulate.simulate(REF, "PENDING")
    assert _adapter().fetch_settlements(date(2026, 12, 15)) == []
    clock.advance(hours=1)
    (settlement,) = _adapter().fetch_settlements(date(2026, 12, 15))
    assert (settlement.feesPaise, settlement.netPaise) == (25000, 2475000)


# ---------------------------------------------------------------------------
# Simulate API
# ---------------------------------------------------------------------------


@pytest.fixture(name="order")
def _order(clock):
    table = boto3.resource("dynamodb").Table("dev-Payment-TOT-2027")
    table.put_item(Item={"orderId": "ord_1", "sk": "ORDER", "profileId": "profile-1"})
    session = _session()
    table.put_item(
        Item={
            "orderId": "ord_1",
            "sk": "ATTEMPT#att_A1",
            "provider": "mock",
            "providerOrderRef": session.providerOrderRef,
        }
    )
    table.put_item(
        Item={"orderId": "ord_1", "sk": "ATTEMPT#att_CASH", "channel": "OFFLINE"}
    )
    links = boto3.resource("dynamodb").Table(LINKS)
    links.put_item(Item={"cognitoUserName": "rider-1", "profileId": "profile-1"})
    links.put_item(Item={"cognitoUserName": "rider-2", "profileId": "profile-2"})
    return table


BODY = {
    "tourId": "TOT-2027",
    "orderId": "ord_1",
    "attemptId": "att_A1",
    "outcome": "SUCCESS",
}


def _call(handler, sub, group, body=None):
    spec = importlib.util.spec_from_file_location("mock_simulate", HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    event = {
        "requestContext": {
            "authorizer": {"jwt": {"claims": {"sub": sub, "cognito:groups": group}}}
        },
        "body": json.dumps(BODY if body is None else body),
    }
    response = getattr(module, handler)(event, None)
    return response["statusCode"], json.loads(response["body"])


def test_rider_drives_their_own_order(order, sent):
    status, body = _call("rider_handler", "rider-1", "RIDER")
    assert status == 202
    assert body["data"] == {"attemptId": "att_A1", "outcome": "SUCCESS"}
    assert len(sent) == 1


@pytest.mark.parametrize("sub", ["rider-2", "nobody"])
def test_another_riders_order_is_not_found(order, sent, sub):
    status, body = _call("rider_handler", sub, "RIDER")
    assert (status, body["error"]["code"]) == (404, "PAYMENT_ORDER_NOT_FOUND")
    assert not sent


def test_administrator_drives_any_order(order, sent):
    assert _call("mgmt_handler", "admin-1", "ADMINISTRATOR")[0] == 202


@pytest.mark.parametrize(
    "handler, group",
    [
        ("mgmt_handler", "SUPER_USER"),
        ("mgmt_handler", "RIDER"),
        ("rider_handler", "ADMINISTRATOR"),
    ],
)
def test_simulate_needs_permission(order, sent, handler, group):
    assert _call(handler, "rider-1", group)[0] == 403
    assert not sent


@pytest.mark.parametrize(
    "change, expected",
    [
        ({"orderId": "ord_9"}, 404),
        ({"tourId": "TOT-0000"}, 404),
        ({"attemptId": "att_missing"}, 400),
        ({"attemptId": "att_CASH"}, 400),
        ({"outcome": "REFUSE"}, 400),
        ({"extra": "x"}, 400),
    ],
)
def test_simulate_rejects_bad_requests(order, sent, change, expected):
    body = {**BODY, **change}
    assert _call("mgmt_handler", "admin-1", "ADMINISTRATOR", body)[0] == expected
    assert not sent


def test_simulate_needs_the_mock_mode(order, sent, monkeypatch):
    monkeypatch.setenv("PAYMENT_ALLOWED_MODES", "SANDBOX")
    status, body = _call("mgmt_handler", "admin-1", "ADMINISTRATOR")
    assert (status, body["error"]["code"]) == (404, "PAYMENT_PROVIDER_UNKNOWN")
    assert not sent
