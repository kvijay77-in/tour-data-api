"""The mock gateway secret is created once, never for prod."""

import sys

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, "scripts")

import seed_payment_secrets  # pylint: disable=wrong-import-position

NAME = "/dev/payments/mock/callback-secret"
REGION = "ap-south-1"


@pytest.fixture(name="ssm")
def _ssm(monkeypatch):
    parameters = {"Environment": "dev", "PaymentAllowedModes": "MOCK,SANDBOX"}
    monkeypatch.setattr(
        seed_payment_secrets, "_stack_parameters", lambda _cfn, _stack: parameters
    )
    with mock_aws():
        yield boto3.client("ssm", region_name=REGION), parameters


def _value(client):
    return client.get_parameter(Name=NAME, WithDecryption=True)["Parameter"]


def test_secret_is_created_once_and_never_printed(ssm, capsys):
    client, _ = ssm
    seed_payment_secrets.main(["--stack-name", "dev"])
    first = _value(client)
    assert first["Type"] == "SecureString"
    assert len(first["Value"]) >= 32

    seed_payment_secrets.main(["--stack-name", "dev"])
    assert _value(client)["Value"] == first["Value"]
    output = capsys.readouterr().out
    assert "Created" in output and "Kept existing" in output
    assert first["Value"] not in output


def test_stack_without_mock_is_skipped(ssm):
    client, parameters = ssm
    parameters["PaymentAllowedModes"] = "SANDBOX"
    seed_payment_secrets.main(["--stack-name", "dev"])
    assert client.describe_parameters()["Parameters"] == []


@pytest.mark.parametrize(
    "stack, environment", [("prod", "prod"), ("release", "prod")]
)
def test_prod_is_refused(ssm, stack, environment):
    client, parameters = ssm
    parameters["Environment"] = environment
    with pytest.raises(SystemExit):
        seed_payment_secrets.main(["--stack-name", stack])
    assert client.describe_parameters()["Parameters"] == []
