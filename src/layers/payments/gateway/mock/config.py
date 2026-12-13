"""Settings the mock reads from ``AppConfig`` ``PAYMENT/SETTINGS``.

The defaults repeat ``foundation.defaults``, which a gateway must not import; a test keeps
the two the same.
"""

from typing import Dict

from dynamodb_utils import get_item

SESSION_TTL_MINUTES = 15
MOCK_DEFAULTS = {"feeBps": 200, "taxBps": 1800, "refundDelaySeconds": 60}


def mock_settings() -> Dict[str, int]:
    """``sessionTtlMinutes``, ``feeBps``, ``taxBps`` and ``refundDelaySeconds``."""
    item = get_item(
        "APP_CONFIG_TABLE", {"configType": "PAYMENT", "configId": "SETTINGS"}
    )
    stored = (item or {}).get("config", {})
    values = {**MOCK_DEFAULTS, **stored.get("mock", {})}
    values["sessionTtlMinutes"] = stored.get("sessionTtlMinutes", SESSION_TTL_MINUTES)
    return {key: int(value) for key, value in values.items()}
