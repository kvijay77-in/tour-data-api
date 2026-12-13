"""Gateway credentials in SSM Parameter Store: ``/<stack>/payments/<provider>/<name>``.

Adapters read values with ``get_secret``; ``credential_status`` reports only whether the
parameters exist. A value is never logged or returned by an API.
"""

import os
import time
from typing import Any, Dict, List, Optional, Tuple

import boto3
from botocore.exceptions import ClientError

MOCK_PROVIDER = "mock"
MOCK_CREDENTIALS = ("callback-secret",)
PROVIDER_CREDENTIALS = ("api-key-id", "api-key-secret", "callback-secret")

# A replaced secret is picked up within this time, without a redeploy.
CACHE_SECONDS = 300

_clients: Dict[str, Any] = {}
_cache: Dict[str, Tuple[float, Optional[str]]] = {}


def _ssm():
    if "ssm" not in _clients:
        _clients["ssm"] = boto3.client("ssm")
    return _clients["ssm"]


def clear_cache() -> None:
    """Drop the cached secrets of this Lambda container."""
    _cache.clear()


def _prefix(provider: str) -> str:
    return f"/{os.environ['STACK_NAME']}/payments/{provider}/"


def get_secret(provider: str, name: str) -> Optional[str]:
    """Decrypted value of a provider's parameter, ``None`` when it does not exist."""
    path = _prefix(provider) + name
    entry = _cache.get(path)
    if entry and entry[0] > time.monotonic():
        return entry[1]
    try:
        value = _ssm().get_parameter(Name=path, WithDecryption=True)["Parameter"][
            "Value"
        ]
    except ClientError as error:
        if error.response["Error"]["Code"] != "ParameterNotFound":
            raise
        value = None
    _cache[path] = (time.monotonic() + CACHE_SECONDS, value)
    return value


def callback_secrets(provider: str) -> List[str]:
    """The current callback signing secret and, during a rotation, the previous one."""
    names = ("callback-secret", "callback-secret-previous")
    return [value for name in names if (value := get_secret(provider, name))]


def credential_status(provider: Optional[str], mode: str) -> Dict[str, Any]:
    """Which credentials of the provider are missing. No provider means all of them."""
    names = MOCK_CREDENTIALS if provider == MOCK_PROVIDER else PROVIDER_CREDENTIALS
    missing = list(names)
    if provider:
        prefix = _prefix(provider)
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
