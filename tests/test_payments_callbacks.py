"""Gateway callback endpoint: size, provider and signature checks, replays, retries."""

import base64
import json
from datetime import datetime, timezone

import boto3
import pytest

from foundation import store
from gateway.mock import simulate, wire
from integration import secrets as payment_secrets
from integration.models import (
    GatewayPaymentEvent,
    GatewayRefundEvent,
    GatewayReversalEvent,
)

# pylint: disable-next=unused-import  # _world is the "world" fixture
from tests.test_payments_orders import (
    STAMP,
    TOUR,
    _handler,
    _items,
    _lookup,
    _of,
    _table,
    _world,
    create,
    retry,
)

CALLBACK = _handler("payment_callback")
SECRET = "callback-test-secret"
BASE_URL = "https://callback.example/dev"


@pytest.fixture(name="gateway")
def _gateway(world, monkeypatch):
    """The order world with the mock's signing secret and callback URL."""
    monkeypatch.setenv("RIDER_PROFILE_TABLE", "o-profiles")
    monkeypatch.setenv("PAYMENT_CALLBACK_BASE_URL", BASE_URL)
    _table(world, "o-profiles", "profileId")
    boto3.client("ssm").put_parameter(
        Name="/test-stack/payments/mock/callback-secret",
        Value=SECRET,
        Type="SecureString",
    )
    payment_secrets.clear_cache()
    yield world
    payment_secrets.clear_cache()


def _post(body, provider="mock", headers=None, encoded=False):
    text = base64.b64encode(body).decode() if encoded else body.decode()
    response = CALLBACK(
        {
            "version": "2.0",
            "pathParameters": {"provider": provider},
            "headers": {
                name.lower(): value
                for name, value in (
                    headers
                    if headers is not None
                    else wire.signed_headers(SECRET, body)
                ).items()
            },
            "body": text,
            "isBase64Encoded": encoded,
        },
        None,
    )
    payload = json.loads(response["body"])
    result = payload["data"] if payload["success"] else payload["error"]["code"]
    return response["statusCode"], result


def _pending():
    status, data = create()
    assert status == 201
    return data["order"]["orderId"]


def _attempt(world, order_id):
    return _of(_items(world, order_id), "ATTEMPT#")[-1]


def _order(world, order_id):
    return _of(_items(world, order_id), "ORDER")[0]


def _success(world, order_id, **changes):
    attempt = _attempt(world, order_id)
    values = {
        "providerEventId": f"evt-{attempt['attemptId']}",
        "providerOrderRef": attempt["providerOrderRef"],
        "status": "SUCCESS",
        "amountPaise": int(attempt["amountPaise"]),
        "occurredAt": STAMP,
        "providerTxnRef": "txn-1",
        "utr": "412345678901",
    }
    return wire.encode(GatewayPaymentEvent(**{**values, **changes}))


@pytest.mark.parametrize("encoded", [False, True])
def test_a_signed_success_pays_the_order(gateway, encoded):
    order_id = _pending()

    assert _post(_success(gateway, order_id), encoded=encoded) == (200, {})

    assert _order(gateway, order_id)["status"] == "PAID"
    (seen,) = _lookup(gateway, "CBEVT#")
    days = (int(seen["expiresAt"]) - datetime.now(timezone.utc).timestamp()) / 86400
    assert 29 < days <= 30


def test_a_replay_changes_nothing(gateway):
    order_id = _pending()
    body = _success(gateway, order_id)
    _post(body)
    before = _items(gateway, order_id)

    assert _post(body) == (200, {})
    assert _items(gateway, order_id) == before


def test_a_large_body_is_rejected(gateway):
    body = b" " * (64 * 1024 + 1)

    assert _post(body) == (413, "PAYLOAD_TOO_LARGE")


def test_an_unknown_provider_is_not_found(gateway):
    assert _post(b"{}", provider="nobody") == (404, "PAYMENT_PROVIDER_UNKNOWN")


@pytest.mark.parametrize(
    "change",
    [
        {wire.SIGNATURE_HEADER: "0" * 64},
        {wire.TIMESTAMP_HEADER: "1000000000"},
        {wire.SIGNATURE_HEADER: ""},
    ],
)
def test_a_bad_or_old_signature_is_rejected_and_counted(gateway, capsys, change):
    order_id = _pending()
    body = _success(gateway, order_id)
    headers = {**wire.signed_headers(SECRET, body), **change}

    assert _post(body, headers=headers) == (401, "PAYMENT_SIGNATURE_INVALID")

    assert _order(gateway, order_id)["status"] == "IN_PROGRESS"
    output = capsys.readouterr()
    (metric,) = [line for line in output.out.splitlines() if "_aws" in line]
    assert json.loads(metric)["PaymentCallbackSignatureFailure"] == 1
    assert headers[wire.SIGNATURE_HEADER] == "" or (
        headers[wire.SIGNATURE_HEADER] not in output.out + output.err
    )


def test_a_missing_secret_is_not_configured(gateway):
    boto3.client("ssm").delete_parameter(
        Name="/test-stack/payments/mock/callback-secret"
    )

    assert _post(b"{}") == (503, "PAYMENT_PROVIDER_NOT_CONFIGURED")


def test_a_write_failure_asks_for_the_callback_again(gateway, monkeypatch):
    order_id = _pending()
    body = _success(gateway, order_id)
    real = store.transact_write

    def broken(_operations):
        raise RuntimeError("DynamoDB is down")

    monkeypatch.setattr(store, "transact_write", broken)
    assert _post(body) == (500, "INTERNAL_ERROR")
    assert not _lookup(gateway, "CBEVT#")

    monkeypatch.setattr(store, "transact_write", real)
    assert _post(body) == (200, {})
    assert _order(gateway, order_id)["status"] == "PAID"


def test_a_lasting_conflict_asks_for_the_callback_again(gateway, monkeypatch):
    order_id = _pending()
    monkeypatch.setattr(store, "try_commit", lambda _operations: False)

    assert _post(_success(gateway, order_id)) == (500, "INTERNAL_ERROR")
    assert not _lookup(gateway, "CBEVT#")


@pytest.mark.parametrize(
    "changes", [{"providerOrderRef": "mock_ord_other"}, {"amountPaise": 1}]
)
def test_an_unusable_result_is_acknowledged_and_not_remembered(gateway, changes):
    order_id = _pending()

    assert _post(_success(gateway, order_id, **changes)) == (200, {})

    assert _order(gateway, order_id)["status"] == "IN_PROGRESS"
    assert not _lookup(gateway, "CBEVT#")


@pytest.mark.parametrize(
    "event",
    [
        GatewayRefundEvent("e1", "rfd", "ord", "SUCCESS", 100, STAMP),
        GatewayReversalEvent("e2", "rev", "ord", "REVERSAL", "REVERSED", 100, STAMP),
    ],
)
def test_a_refund_or_reversal_of_an_unknown_reference_is_not_remembered(gateway, event):
    assert _post(wire.encode(event)) == (200, {})
    assert not _lookup(gateway, "CBEVT#")


def test_a_reversal_before_its_success_is_sent_again(gateway):
    order_id = _pending()
    ref = _attempt(gateway, order_id)["providerOrderRef"]
    event = GatewayReversalEvent(
        "e3", "rev", ref, "REVERSAL", "REVERSED", 150000, STAMP
    )

    assert _post(wire.encode(event)) == (500, "INTERNAL_ERROR")
    assert not _lookup(gateway, "CBEVT#")


@pytest.fixture(name="delivered")
def _delivered(monkeypatch):
    """Route the mock's HTTP callbacks to the callback handler."""
    answers = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def urlopen(request, **_kwargs):
        assert request.full_url == f"{BASE_URL}/v1/payments/callbacks/mock"
        answers.append(_post(request.data, headers=dict(request.header_items())))
        assert answers[-1][0] == 200
        return Response()

    monkeypatch.setattr(simulate.urllib.request, "urlopen", urlopen)
    return answers


@pytest.mark.parametrize(
    "outcome, calls, order_status, attempt_status",
    [
        ("SUCCESS", 1, "PAID", "SUCCESS"),
        ("DUPLICATE_SUCCESS", 2, "PAID", "SUCCESS"),
        ("LATE_SUCCESS", 2, "PAID", "SUCCESS"),
        ("FAILURE", 1, "OPEN", "FAILED"),
        ("CANCEL", 1, "OPEN", "FAILED"),
        ("TIMEOUT", 1, "OPEN", "EXPIRED"),
        ("REVERSAL", 2, "REVERSED", "REVERSED"),
    ],
)
def test_the_mock_outcomes_arrive_through_the_endpoint(
    gateway, delivered, outcome, calls, order_status, attempt_status
):
    order_id = _pending()

    simulate.simulate(_attempt(gateway, order_id)["providerOrderRef"], outcome)

    assert len(delivered) == calls
    order = _order(gateway, order_id)
    assert (order["status"], order.get("flags")) == (order_status, [])
    assert _attempt(gateway, order_id)["attemptStatus"] == attempt_status
    records = gateway.Table(f"test-stack-EventActivityLogs-{TOUR}").scan()["Items"]
    # A reversal leaves the activity record.
    (record,) = records
    assert record["outcome"] == (
        "PAYMENT_PENDING" if order_status == "OPEN" else "COMPLETED"
    )
    if order_status == "OPEN":
        assert retry(order_id)[0] == 201
