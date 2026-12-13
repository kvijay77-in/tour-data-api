"""Which adapter serves a provider or a gateway mode.

Adapters are imported on first use, so a Lambda loads only the provider it talks to. A new
provider is one more ``ADAPTER_MODULES`` entry.
"""

import importlib
import os
from typing import List, Optional

from integration.errors import ProviderNotConfigured, UnknownProvider
from integration.port import GatewayPort
from integration.secrets import MOCK_PROVIDER

MOCK_MODE = "MOCK"
# Payee shown in MOCK mode while no merchant name is saved.
MOCK_PAYEE_NAME = "Cycling Tour (Mock)"
# Provider name -> module with an ``Adapter`` class implementing ``GatewayPort``.
ADAPTER_MODULES = {MOCK_PROVIDER: "gateway.mock.adapter"}


def allowed_modes() -> List[str]:
    """Gateway modes this environment may use. Empty (nothing allowed) when unset."""
    raw = os.environ.get("PAYMENT_ALLOWED_MODES", "")
    return [mode.strip() for mode in raw.split(",") if mode.strip()]


def _mock_allowed() -> bool:
    # An unset environment counts as prod.
    return (
        MOCK_MODE in allowed_modes() and os.environ.get("ENVIRONMENT", "prod") != "prod"
    )


def adapter_for(provider: str) -> GatewayPort:
    """Adapter of a provider, as named by a stored attempt or a callback path."""
    module = ADAPTER_MODULES.get(provider)
    if not module or (provider == MOCK_PROVIDER and not _mock_allowed()):
        raise UnknownProvider()
    return importlib.import_module(module).Adapter()


def provider_for_mode(
    mode: str, merchant_provider: Optional[str] = None
) -> Optional[str]:
    """``mock`` in ``MOCK`` mode, otherwise the merchant's real provider, if any."""
    if mode == MOCK_MODE:
        return MOCK_PROVIDER
    return None if merchant_provider == MOCK_PROVIDER else merchant_provider


def adapter_for_mode(mode: str, merchant_provider: Optional[str] = None) -> GatewayPort:
    """Adapter for a new payment in the mode."""
    provider = provider_for_mode(mode, merchant_provider)
    if mode not in allowed_modes() or not provider:
        raise ProviderNotConfigured()
    try:
        return adapter_for(provider)
    except UnknownProvider as error:
        raise ProviderNotConfigured() from error
