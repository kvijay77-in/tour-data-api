"""Tests for the pre-deployment nested stack check."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "check_nested_stacks", ROOT / "scripts" / "check_nested_stacks.py"
)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

WITH_PAYMENTS = """
Parameters:
  NotAResource:
    Type: AWS::CloudFormation::Stack
Resources:
  # comment
  Table:
    Type: AWS::DynamoDB::Table
  PaymentsStack:
    Type: AWS::Serverless::Application
    Properties:
      Location: stacks/payments/template.yaml
Outputs:
  Name:
    Value: x
"""
WITHOUT_PAYMENTS = "Resources:\n  Table:\n    Type: AWS::DynamoDB::Table\n"


def _aws(monkeypatch, returncode=0, stderr="", resources=()):
    body = json.dumps({"StackResourceSummaries": list(resources)})
    monkeypatch.setattr(
        check.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, returncode, body, stderr),
    )


def _run(monkeypatch, tmp_path, template):
    (tmp_path / "template.yaml").write_text(template, encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check",
            "--config-env=default",
            f"--config-file={ROOT / 'samconfig.toml'}",
            f"--template={tmp_path / 'template.yaml'}",
        ],
    )
    return check.main()


def _nested(status="UPDATE_COMPLETE"):
    return {
        "LogicalResourceId": "PaymentsStack",
        "ResourceType": "AWS::CloudFormation::Stack",
        "ResourceStatus": status,
    }


@pytest.fixture(autouse=True)
def _no_override(monkeypatch):
    monkeypatch.delenv(check.OVERRIDE, raising=False)


def test_finds_only_nested_stack_resources():
    assert check.template_nested_stacks(WITH_PAYMENTS) == {"PaymentsStack"}


def test_passes_when_template_keeps_the_nested_stack(monkeypatch, tmp_path):
    _aws(monkeypatch, resources=[_nested()])
    assert _run(monkeypatch, tmp_path, WITH_PAYMENTS) == 0


def test_stops_when_nested_stack_would_be_removed(monkeypatch, tmp_path, capsys):
    _aws(monkeypatch, resources=[_nested()])
    assert _run(monkeypatch, tmp_path, WITHOUT_PAYMENTS) == 1
    assert "PaymentsStack" in capsys.readouterr().err


def test_override_allows_removal(monkeypatch, tmp_path):
    _aws(monkeypatch, resources=[_nested()])
    monkeypatch.setenv(check.OVERRIDE, "true")
    assert _run(monkeypatch, tmp_path, WITHOUT_PAYMENTS) == 0


def test_passes_when_stack_does_not_exist(monkeypatch, tmp_path):
    _aws(monkeypatch, returncode=254, stderr="Stack with id dev does not exist")
    assert _run(monkeypatch, tmp_path, WITHOUT_PAYMENTS) == 0


def test_stops_when_aws_cannot_be_read(monkeypatch, tmp_path):
    _aws(monkeypatch, returncode=254, stderr="AccessDenied")
    assert _run(monkeypatch, tmp_path, WITH_PAYMENTS) == 1
