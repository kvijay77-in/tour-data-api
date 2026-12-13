"""Gateway credentials in SSM Parameter Store: ``/<stack>/payments/<provider>/<name>``.

This module reports only whether parameters exist. Values are never returned by an API.
"""

import os
from typing import Any, Dict, Optional

import boto3

MOCK_PROVIDER = "mock"
MOCK_CREDENTIALS = ("callback-secret",)
PROVIDER_CREDENTIALS = ("api-key-id", "api-key-secret", "callback-secret")

_clients: Dict[str, Any] = {}


def _ssm():
    if "ssm" not in _clients:
        _clients["ssm"] = boto3.client("ssm")
    return _clients["ssm"]


def credential_status(provider: Optional[str], mode: str) -> Dict[str, Any]:
    """Which credentials of the provider are missing. No provider means all of them."""
    names = MOCK_CREDENTIALS if provider == MOCK_PROVIDER else PROVIDER_CREDENTIALS
    missing = list(names)
    if provider:
        prefix = f"/{os.environ['STACK_NAME']}/payments/{provider}/"
        pages = (
            _ssm()
            .get_paginator("describe_parameters")
            .paginate(
                ParameterFilters=[
                    {
                        "Key": "Name",
                        "Option": "Equals",
                        "Values": [prefix + name for name in names],
                    }
                ]
            )
        )
        found = {
            parameter["Name"] for page in pages for parameter in page["Parameters"]
        }
        missing = [name for name in names if prefix + name not in found]
    return {
        "provider": provider,
        "mode": mode,
        "configured": not missing,
        "missing": missing,
    }
