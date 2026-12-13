"""Payment settings, merchant, per-tour switch, credential status and their APIs."""

import importlib.util
import json
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

import dynamodb_utils
from foundation import audit, settings
from integration import secrets
from validation import ValidationError

FUNCTIONS = Path(__file__).resolve().parents[1] / "src" / "functions" / "payments"
APP_CONFIG = "payments-test-app-config"
TOURS = "payments-test-tour-master"


def _handler(name):
    spec = importlib.util.spec_from_file_location(name, FUNCTIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.lambda_handler


def _call(name, group="ADMINISTRATOR", body=None, path=None):
    event = {
        "requestContext": {
            "authorizer": {
                "jwt": {"claims": {"sub": "admin-1", "cognito:groups": group}}
            }
        },
        "body": body if isinstance(body, str) or body is None else json.dumps(body),
        "pathParameters": path,
    }
    response = _handler(name)(event, None)
    return response["statusCode"], json.loads(response["body"])


def _create_table(name, *keys):
    boto3.resource("dynamodb").create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": key, "KeyType": kind}
            for key, kind in zip(keys, ("HASH", "RANGE"))
        ],
        AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in keys],
        BillingMode="PAY_PER_REQUEST",
    )
    return boto3.resource("dynamodb").Table(name)


@pytest.fixture(name="tables")
def _tables(monkeypatch):
    monkeypatch.setenv("APP_CONFIG_TABLE", APP_CONFIG)
    monkeypatch.setenv("TOUR_MASTER_TABLE", TOURS)
    monkeypatch.setenv("STACK_NAME", "dev")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("PAYMENT_ALLOWED_MODES", "MOCK,SANDBOX")
    with mock_aws():
        monkeypatch.setattr(dynamodb_utils, "TABLES", {})
        monkeypatch.setattr(secrets, "_clients", {})
        settings.clear_cache()
        yield (
            _create_table(APP_CONFIG, "configType", "configId"),
            _create_table(TOURS, "tourId"),
        )
        settings.clear_cache()


def _put_secret(provider, name):
    boto3.client("ssm").put_parameter(
        Name=f"/dev/payments/{provider}/{name}", Value="x", Type="SecureString"
    )


# ---------------------------------------------------------------------------
# Settings and the switch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("environment, mode", [("dev", "MOCK"), ("prod", "LIVE")])
def test_settings_default_to_off(tables, monkeypatch, environment, mode):
    monkeypatch.setenv("ENVIRONMENT", environment)
    current = settings.get_settings()
    assert current["enabled"] is False
    assert current["mode"] == mode


def test_switch_needs_platform_mode_and_tour(tables, monkeypatch):
    tour = {"paymentsEnabled": True}
    assert not settings.payments_available(tour)
    settings.update_settings({"enabled": True}, "admin-1")
    assert settings.payments_available(tour)
    assert not settings.payments_available({})
    monkeypatch.setenv("PAYMENT_ALLOWED_MODES", "SANDBOX")
    assert not settings.payments_available(tour)


def test_reads_are_cached_for_sixty_seconds(tables, monkeypatch):
    app_config, _ = tables
    clock = [1000.0]
    monkeypatch.setattr(settings.time, "monotonic", lambda: clock[0])
    assert settings.get_settings()["enabled"] is False
    app_config.put_item(
        Item={
            "configType": "PAYMENT",
            "configId": "SETTINGS",
            "version": 1,
            "config": {"enabled": True, "maxAmountPaise": 500},
        }
    )
    clock[0] += 59
    assert settings.get_settings()["enabled"] is False
    clock[0] += 2
    current = settings.get_settings()
    assert current["enabled"] is True
    assert current["maxAmountPaise"] == 500
    assert isinstance(current["maxAmountPaise"], int)


def test_update_is_partial_audited_and_keeps_history(tables):
    app_config, _ = tables
    for amount in range(100, 122):
        settings.update_settings({"maxAmountPaise": amount}, "admin-1")
    item = app_config.get_item(Key={"configType": "PAYMENT", "configId": "SETTINGS"})[
        "Item"
    ]
    assert item["version"] == 22
    assert item["updatedBy"] == "admin-1"
    assert item["config"]["maxAmountPaise"] == 121
    assert item["config"]["sessionTtlMinutes"] == 15
    assert len(item["history"]) == audit.HISTORY_LIMIT
    assert item["history"][-1]["config"]["maxAmountPaise"] == 120


def test_concurrent_change_is_rejected(tables):
    stale = None
    audit.save_config("SETTINGS", stale, {"enabled": True}, "admin-1")
    with pytest.raises(audit.PaymentError) as error:
        audit.save_config("SETTINGS", stale, {"enabled": False}, "admin-2")
    assert error.value.code == "PAYMENT_STATE_CHANGED"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"unknown": 1},
        {"enabled": "yes"},
        {"maxAmountPaise": 99},
        {"sessionTtlMinutes": 0},
        {"pollIntervalMinutes": 2.5},
        {"pollLimitHours": True},
        {"pollBackoffMinutes": []},
        {"settlementFetchHourIst": 24},
        {"riderRateLimit": {"count": 1}},
        {"mock": {"feeBps": 1, "taxBps": 1, "refundDelaySeconds": -1}},
    ],
)
def test_invalid_settings_are_rejected(tables, body):
    with pytest.raises(ValidationError):
        settings.validate_settings_update(body)


def test_settings_api(tables):
    status, body = _call("get_payment_settings")
    assert status == 200
    assert body["data"]["allowedModes"] == ["MOCK", "SANDBOX"]
    assert body["data"]["updatedBy"] is None

    status, body = _call("put_payment_settings", body={"enabled": True})
    assert (status, body["data"]["enabled"]) == (200, True)
    assert body["data"]["updatedBy"] == "admin-1"

    status, body = _call("put_payment_settings", body={"mode": "LIVE"})
    assert (status, body["error"]["code"]) == (422, "MODE_NOT_ALLOWED")

    status, body = _call("put_payment_settings", body="not json")
    assert (status, body["error"]["code"]) == (400, "VALIDATION_ERROR")


@pytest.mark.parametrize(
    "name",
    [
        "get_payment_settings",
        "put_payment_settings",
        "get_payment_merchant",
        "put_payment_merchant",
        "set_tour_payments_enabled",
    ],
)
@pytest.mark.parametrize("group", ["SUPER_USER", "RIDER", "GUEST"])
def test_management_apis_need_payment_manage(tables, name, group):
    status, _ = _call(name, group=group, body={"enabled": True})
    assert status == 403


def test_config_api_is_open_to_any_signed_in_user(tables):
    status, body = _call("get_payment_config", group="RIDER")
    assert status == 200
    assert body["data"] == {
        "enabled": False,
        "mode": "MOCK",
        "merchantDisplayName": "Cycling Tour (Mock)",
    }
    settings.update_settings({"enabled": True, "mode": "SANDBOX"}, "admin-1")
    _, body = _call("get_payment_config", group="RIDER")
    assert body["data"] == {
        "enabled": True,
        "mode": "SANDBOX",
        "merchantDisplayName": None,
    }


# ---------------------------------------------------------------------------
# Merchant and credentials
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"apiKeySecret": "x"},
        {"displayName": ""},
        {"displayName": "x" * 101},
        {"payeeVpa": "no-handle"},
        {"settlementAccountMasked": "XXXX54321"},
        {"settlementAccountMasked": "123456789012"},
        {"provider": "../other"},
        {"contactEmail": "nobody"},
        {"contactPhone": "call me"},
    ],
)
def test_invalid_merchant_is_rejected(tables, body):
    with pytest.raises(ValidationError):
        settings.validate_merchant_update(body)


def test_merchant_api_never_returns_secret_values(tables):
    _put_secret("mock", "callback-secret")
    status, body = _call(
        "put_payment_merchant",
        body={"displayName": "Cycling Tour", "payeeVpa": "tour@okaxis"},
    )
    assert status == 200
    status, body = _call(
        "put_payment_merchant", body={"settlementAccountMasked": "XXXXXX4321"}
    )
    assert body["data"]["displayName"] == "Cycling Tour"
    assert body["data"]["settlementAccountMasked"] == "XXXXXX4321"
    _, body = _call("get_payment_merchant")
    assert body["data"]["merchantId"] is None
    assert body["data"]["credentials"] == {
        "provider": "mock",
        "mode": "MOCK",
        "configured": True,
        "missing": [],
    }


def test_credentials_follow_the_provider_outside_mock_mode(tables):
    settings.update_settings({"mode": "SANDBOX"}, "admin-1")
    status = settings.merchant_view()["credentials"]
    assert status["provider"] is None
    assert not status["configured"]

    _put_secret("example", "api-key-id")
    _put_secret("example", "callback-secret")
    credentials = settings.update_merchant({"provider": "example"}, "admin-1")[
        "credentials"
    ]
    assert credentials["missing"] == ["api-key-secret"]
    assert not credentials["configured"]


# ---------------------------------------------------------------------------
# Per-tour switch
# ---------------------------------------------------------------------------


def _set_enabled(tour_id, enabled=True):
    return _call(
        "set_tour_payments_enabled",
        body={"enabled": enabled},
        path={"tourId": tour_id},
    )


def test_tour_can_be_enabled_only_when_provisioned(tables):
    _, tours = tables
    tours.put_item(Item={"tourId": "TOT-NEW", "status": "PLANNING"})
    tours.put_item(
        Item={"tourId": "TOT-OLD", "status": "ARCHIVED", "provisionedAt": "x"}
    )
    tours.put_item(
        Item={"tourId": "TOT-2027", "status": "OPEN", "provisionedAt": "x", "name": "n"}
    )

    status, body = _set_enabled("TOT-NONE")
    assert (status, body["error"]["code"]) == (404, "TOUR_NOT_FOUND")
    assert "Item" not in tours.get_item(Key={"tourId": "TOT-NONE"})
    for tour_id in ("TOT-NEW", "TOT-OLD"):
        status, body = _set_enabled(tour_id)
        assert (status, body["error"]["code"]) == (409, "TOUR_NOT_PROVISIONED")

    status, body = _set_enabled("TOT-2027")
    assert status == 200
    assert body["data"] == {"tourId": "TOT-2027", "paymentsEnabled": True}
    item = tours.get_item(Key={"tourId": "TOT-2027"})["Item"]
    assert item["paymentsEnabled"] is True
    assert item["name"] == "n"

    status, body = _call(
        "set_tour_payments_enabled",
        body={"enabled": "true"},
        path={"tourId": "TOT-2027"},
    )
    assert (status, body["error"]["code"]) == (400, "VALIDATION_ERROR")
