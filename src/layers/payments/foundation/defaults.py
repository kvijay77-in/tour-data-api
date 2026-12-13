"""Default payment configuration.

Plain data with no imports, so ``scripts/seed_app_config.py`` seeds the same values the
Lambdas fall back to.
"""

SETTINGS_DEFAULTS = {
    "enabled": False,
    "maxAmountPaise": 50000000,
    "sessionTtlMinutes": 15,
    "pollIntervalMinutes": 5,
    "pollBackoffMinutes": [1, 2, 5, 10, 30, 60, 120, 240, 480, 720],
    "pollLimitHours": 48,
    "settlementFetchHourIst": 10,
    "settlementMissingAfterDays": 3,
    "riderRateLimit": {"count": 10, "windowMinutes": 5},
    "mock": {"feeBps": 200, "taxBps": 1800, "refundDelaySeconds": 60},
}

BANK_CSV_FORMAT_DEFAULT = {
    "headers": {
        "date": "date",
        "type": "transaction type",
        "description": "description",
        "debit": "debit amount",
        "credit": "credit amount",
    },
    "headerRowIndex": 0,
    "delimiter": ",",
    "dateFormats": ["DD/MM/YYYY", "YYYY-MM-DD"],
    "decimalSeparator": ".",
    "referencePatterns": {
        "utr": r"\b\d{12}\b",
        "settlementId": {"mock": r"\bmock_stl_[A-Za-z0-9]+\b"},
    },
    "maxFileBytes": 5242880,
}


def default_mode(environment: str) -> str:
    """Gateway mode of an environment that has no stored setting."""
    return "LIVE" if environment == "prod" else "MOCK"
