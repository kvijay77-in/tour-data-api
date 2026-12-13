"""Payment Integration: registry, secrets, callback verification and normalised models."""

import dataclasses
import hashlib
import hmac
import sys
import types
from datetime import date

import boto3
import pytest
from moto import mock_aws

from foundation.errors import PaymentError
from integration import callbacks, models, registry, secrets
from integration.errors import InvalidSignature, ProviderNotConfigured, UnknownProvider

NOW = 1_796_464_931
BODY = b'{"event":"payment"}'


class FakeAdapter:
    """Stands in for a provider: verifies with the stored secrets, then "parses"."""

    provider = "mock"
    seen_headers = None

    def verify_and_parse_callback(self, headers, raw_body):
        type(self).seen_headers = headers
        callbacks.verify_signature(
            secrets.callback_secrets(self.provider),
            headers.get("x-mock-timestamp"),
            headers.get("x-mock-signature"),
            raw_body,
        )
        return ["parsed"]


@pytest.fixture(name="environment", autouse=True)
def _environment(monkeypatch):
    monkeypatch.setenv("STACK_NAME", "dev")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("PAYMENT_ALLOWED_MODES", "MOCK,SANDBOX")
    module = types.ModuleType("gateway.mock.adapter")
    module.Adapter = FakeAdapter
    monkeypatch.setitem(sys.modules, "gateway.mock.adapter", module)
    monkeypatch.setattr(secrets, "_clients", {})
    secrets.clear_cache()
    yield monkeypatch
    secrets.clear_cache()


@pytest.fixture(name="ssm")
def _ssm(aws_credentials):
    with mock_aws():
        yield boto3.client("ssm")


def _put(ssm, name, value):
    ssm.put_parameter(
        Name=f"/dev/payments/mock/{name}",
        Value=value,
        Type="SecureString",
        Overwrite=True,
    )


def _sign(secret, timestamp=NOW, body=BODY):
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def _headers(secret, timestamp=NOW):
    return {
        "X-Mock-Timestamp": str(timestamp),
        "X-Mock-Signature": _sign(secret, timestamp),
    }


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def test_mock_adapter_is_selected_where_mock_is_allowed():
    assert isinstance(registry.adapter_for("mock"), FakeAdapter)
    assert isinstance(registry.adapter_for_mode("MOCK"), FakeAdapter)


@pytest.mark.parametrize(
    "variable, value",
    [
        ("ENVIRONMENT", "prod"),
        ("ENVIRONMENT", None),
        ("PAYMENT_ALLOWED_MODES", "SANDBOX"),
        ("PAYMENT_ALLOWED_MODES", None),
    ],
)
def test_mock_adapter_is_refused(environment, variable, value):
    if value is None:
        environment.delenv(variable)
    else:
        environment.setenv(variable, value)
    with pytest.raises(UnknownProvider) as unknown:
        registry.adapter_for("mock")
    assert unknown.value.status_code == 404
    with pytest.raises(ProviderNotConfigured) as error:
        registry.adapter_for_mode("MOCK")
    assert error.value.code == "PAYMENT_PROVIDER_NOT_CONFIGURED"
    assert error.value.status_code == 503


@pytest.mark.parametrize("provider", [None, "", "example", "mock", "../mock"])
def test_real_mode_needs_a_registered_real_provider(provider):
    with pytest.raises(ProviderNotConfigured):
        registry.adapter_for_mode("SANDBOX", provider)


def test_real_mode_uses_the_merchant_provider(environment):
    module = types.ModuleType("gateway.example")
    module.Adapter = FakeAdapter
    environment.setitem(sys.modules, "gateway.example", module)
    environment.setitem(registry.ADAPTER_MODULES, "example", "gateway.example")
    assert isinstance(registry.adapter_for_mode("SANDBOX", "example"), FakeAdapter)
    with pytest.raises(ProviderNotConfigured):
        registry.adapter_for_mode("LIVE", "example")


def test_errors_are_payment_errors():
    for error in (UnknownProvider(), ProviderNotConfigured(), InvalidSignature()):
        assert isinstance(error, PaymentError)


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------


def test_secrets_are_cached_for_five_minutes(environment, ssm):
    clock = [1000.0]
    environment.setattr(secrets.time, "monotonic", lambda: clock[0])
    assert secrets.get_secret("mock", "callback-secret") is None
    _put(ssm, "callback-secret", "first")
    clock[0] += 299
    assert secrets.get_secret("mock", "callback-secret") is None
    clock[0] += 2
    assert secrets.get_secret("mock", "callback-secret") == "first"
    _put(ssm, "callback-secret", "second")
    assert secrets.get_secret("mock", "callback-secret") == "first"
    clock[0] += 301
    assert secrets.get_secret("mock", "callback-secret") == "second"


def test_callback_secrets_include_the_previous_one(ssm):
    _put(ssm, "callback-secret", "new")
    assert secrets.callback_secrets("mock") == ["new"]
    secrets.clear_cache()
    _put(ssm, "callback-secret-previous", "old")
    assert secrets.callback_secrets("mock") == ["new", "old"]


# ---------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------


@pytest.fixture(name="clock")
def _clock(environment):
    environment.setattr(callbacks.time, "time", lambda: NOW)


@pytest.mark.parametrize("secret", ["new", "old"])
def test_callback_signed_with_current_or_previous_secret(ssm, clock, secret):
    _put(ssm, "callback-secret", "new")
    _put(ssm, "callback-secret-previous", "old")
    assert callbacks.verify_and_parse("mock", _headers(secret), BODY) == ["parsed"]
    assert set(FakeAdapter.seen_headers) == {"x-mock-timestamp", "x-mock-signature"}


@pytest.mark.parametrize("offset", [-300, 300])
def test_timestamp_at_the_window_edge_is_accepted(clock, offset):
    callbacks.verify_signature(["s"], str(NOW + offset), _sign("s", NOW + offset), BODY)


@pytest.mark.parametrize(
    "timestamp, signature, body",
    [
        (str(NOW), _sign("other"), BODY),
        (str(NOW), _sign("s"), BODY + b" "),
        (str(NOW - 301), _sign("s", NOW - 301), BODY),
        (str(NOW + 301), _sign("s", NOW + 301), BODY),
        (None, _sign("s"), BODY),
        (str(NOW), None, BODY),
        ("soon", _sign("s", "soon"), BODY),
        ("9" * 5000, _sign("s"), BODY),
        (str(NOW), "not-ascii-é", BODY),
    ],
)
def test_bad_or_old_signature_is_rejected(clock, timestamp, signature, body):
    with pytest.raises(InvalidSignature) as error:
        callbacks.verify_signature(["s"], timestamp, signature, body)
    assert error.value.status_code == 401


def test_missing_secret_is_a_configuration_error(ssm, clock):
    with pytest.raises(ProviderNotConfigured):
        callbacks.verify_and_parse("mock", _headers("s"), BODY)


def test_unknown_provider_callback():
    with pytest.raises(UnknownProvider):
        callbacks.verify_and_parse("nobody", {}, BODY)


# ---------------------------------------------------------------------------
# Normalised models
# ---------------------------------------------------------------------------


def _payment(**changes):
    values = {
        "providerEventId": "evt_1",
        "providerOrderRef": "ref_1",
        "status": "FAILED",
        "amountPaise": 100,
        "occurredAt": "2026-12-05T10:00:00Z",
    }
    return models.GatewayPaymentEvent(**{**values, **changes})


def test_statuses_and_failure_codes_are_normalised():
    event = _payment(failureCode="DECLINED")
    assert event.status is models.GatewayPaymentStatus.FAILED
    assert event.failureCode is models.FailureCode.DECLINED
    assert _payment(failureCode="U30-BANK").failureCode is models.FailureCode.UNKNOWN
    assert _payment().failureCode is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        event.status = models.GatewayPaymentStatus.SUCCESS


@pytest.mark.parametrize(
    "changes",
    [{"status": "PAID"}, {"amountPaise": -1}, {"amountPaise": 1.5}],
)
def test_invalid_event_values_are_rejected(changes):
    with pytest.raises(ValueError):
        _payment(**changes)


def test_refund_and_reversal_events_are_normalised():
    refund = models.GatewayRefundEvent(
        "evt_2", "rfd_ref", "ref_1", "SUCCESS", 100, "now"
    )
    reversal = models.GatewayReversalEvent(
        "evt_3", "rev_ref", "ref_1", "DISPUTE", "LOST", 100, "now"
    )
    assert refund.status is models.GatewayRefundStatus.SUCCESS
    assert reversal.type is models.ReversalType.DISPUTE
    assert reversal.status is models.ReversalStatus.LOST
    with pytest.raises(ValueError):
        models.GatewayRefundEvent("e", "r", "o", "EXPIRED", 1, "now")


def test_settlement_amounts_may_be_negative():
    line = models.GatewaySettlementLine("REFUND", "rfd_ref", -100, 0, 0, -100)
    settlement = models.GatewaySettlement(
        "mock", "mock_stl_1", date(2026, 12, 6), -100, 0, 0, -100, [line]
    )
    assert settlement.lines == (line,)
    assert line.type is models.SettlementLineType.REFUND
    with pytest.raises(ValueError):
        models.GatewaySettlementLine("REFUND", "rfd_ref", "-100", 0, 0, -100)
